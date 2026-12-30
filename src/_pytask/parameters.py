"""Contains common parameters for the commands of the command line interface."""

from __future__ import annotations

import importlib.util
import weakref
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any

import click
from click import Context

from _pytask.click import get_command
from _pytask.config.utils import set_defaults_from_config
from _pytask.path import import_path
from _pytask.pluginmanager import hookimpl
from _pytask.pluginmanager import register_hook_impls_from_modules
from _pytask.pluginmanager import storage

if TYPE_CHECKING:
    from collections.abc import Iterable

    from pluggy import PluginManager

    from _pytask.config.schema import ConfigSchema


_LOADED_HOOK_MODULES: weakref.WeakKeyDictionary[Any, set[str]] = (
    weakref.WeakKeyDictionary()
)
_EXTENDED_HOOK_CLI_MODULES: weakref.WeakKeyDictionary[Any, set[str]] = (
    weakref.WeakKeyDictionary()
)

_CONFIG_OPTION = click.Option(
    ["-c", "--config"],
    default=None,
    callback=set_defaults_from_config,
    is_eager=True,
    expose_value=False,
    type=click.Path(
        exists=True,
        file_okay=True,
        dir_okay=False,
        readable=True,
        allow_dash=False,
        path_type=Path,
        resolve_path=True,
    ),
    help="Path to configuration file.",
)
"""click.Option: An option for the --config flag."""


_NO_CONFIG_OPTION = click.Option(
    ["--no-config"],
    is_flag=True,
    default=False,
    is_eager=True,
    help="Ignore configuration files.",
)

_STRICT_CONFIG_OPTION = click.Option(
    ["--strict-config"],
    is_flag=True,
    default=False,
    is_eager=True,
    help="Turn configuration warnings into errors.",
)

_OVERRIDE_OPTION = click.Option(
    ["-O", "--override"],
    multiple=True,
    type=str,
    default=(),
    help=(
        "Override a configuration option, e.g. '-O plugins.foo.bar=1'. Can be repeated."
    ),
)

_PATH_ARGUMENT = click.Argument(
    ["paths"],
    nargs=-1,
    type=click.Path(exists=True, resolve_path=True, path_type=Path),
    is_eager=True,
)
"""click.Argument: An argument for paths."""


def _load_hook_module_names(  # noqa: C901
    values: Iterable[str | Path], *, config_path: Path | None = None
) -> list[str]:
    """Resolve and register hook modules on the stored plugin manager."""
    raw_values = list(values)
    if not raw_values:
        return []

    parsed_modules: list[str] = []
    for raw_module_name in raw_values:
        module_name = str(raw_module_name)
        if module_name.endswith(".py"):
            path = Path(module_name)
            if not path.is_absolute():
                base = (
                    config_path.parent.resolve()
                    if config_path is not None
                    else Path.cwd()
                )
                path = base.joinpath(path).resolve()
            if not path.exists():
                msg = (
                    f"The hook module {path} does not exist. "
                    "Please provide a valid path."
                )
                raise click.BadParameter(msg, param_hint="'--hook-module'")
            module = import_path(path, path.parent)
            parsed_modules.append(module.__name__)
        else:
            spec = importlib.util.find_spec(module_name)
            if spec is None:
                msg = (
                    f"The hook module {module_name!r} is not importable. "
                    "Please provide a valid module name."
                )
                raise click.BadParameter(msg, param_hint="'--hook-module'")
            parsed_modules.append(module_name)

    pm = storage.get()
    loaded = _LOADED_HOOK_MODULES.setdefault(pm, set())
    new_modules = [m for m in parsed_modules if m not in loaded]
    if new_modules:

        class HookModule:
            @staticmethod
            @hookimpl
            def pytask_add_hooks(pm: PluginManager) -> None:
                """Add hooks."""
                register_hook_impls_from_modules(pm, new_modules)

        pm.register(HookModule)
        loaded.update(new_modules)
        from _pytask.config.setup import build_schema  # noqa: PLC0415
        from _pytask.config.setup import get_cli  # noqa: PLC0415
        from _pytask.config.setup import invalidate_schema  # noqa: PLC0415

        cli = get_cli()
        extended = _EXTENDED_HOOK_CLI_MODULES.setdefault(cli, set())
        for module_name in new_modules:
            module = importlib.import_module(module_name)
            module_key = str(getattr(module, "__file__", module_name) or module_name)
            extend = getattr(module, "pytask_extend_command_line_interface", None)
            if extend is not None and module_key not in extended:
                extend(cli=cli)
                extended.add(module_key)
        invalidate_schema(pm)
        build_schema(pm, cli=cli)
    return parsed_modules


def _hook_module_callback(
    ctx: Context,
    name: str,  # noqa: ARG001
    value: tuple[str, ...],
) -> Iterable[str | Path]:
    """Register the user's hook modules from the configuration file."""
    if not value:
        return value
    config_path = ctx.params.get("config")
    if not isinstance(config_path, Path) and config_path is not None:
        config_path = Path(config_path)
    return _load_hook_module_names(value, config_path=config_path)


def preload_hook_modules(args: list[str]) -> None:  # noqa: C901, PLR0912
    """Load hook modules early enough to register their CLI options."""
    hook_modules: list[str] = []
    config_path: Path | None = None
    raw_args = [str(a) for a in args]
    no_config = "--no-config" in raw_args
    i = 0
    while i < len(raw_args):
        arg = raw_args[i]
        if arg in {"--hook-module", "--hook_module"}:
            if i + 1 < len(raw_args):
                hook_modules.append(raw_args[i + 1])
                i += 2
                continue
        elif arg.startswith("--hook-module="):
            hook_modules.append(arg.split("=", 1)[1])
        elif arg in {"-c", "--config"}:
            if i + 1 < len(raw_args):
                config_path = Path(raw_args[i + 1]).resolve()
                i += 2
                continue
        elif arg.startswith("--config="):
            config_path = Path(arg.split("=", 1)[1]).resolve()
        i += 1

    if no_config:
        config_path = None
    elif config_path is None and not hook_modules:
        from _pytask.config.utils import find_project_root_and_config  # noqa: PLC0415

        path_candidates = [
            Path(arg).resolve()
            for arg in raw_args
            if not arg.startswith("-") and Path(arg).exists()
        ]
        try:
            _, discovered = find_project_root_and_config(
                path_candidates or [Path.cwd()]
            )
        except Exception:  # noqa: BLE001
            discovered = None
        if discovered is not None:
            config_path = discovered

    if config_path is not None and config_path.exists() and not hook_modules:
        try:
            from _pytask.config.compat import read_config_file  # noqa: PLC0415

            values, _ = read_config_file(config_path)
        except Exception:  # noqa: BLE001
            values = {}
        raw = values.get("hook_module") if isinstance(values, dict) else None
        if raw:
            hook_modules.extend(
                str(v) for v in ([raw] if isinstance(raw, str) else raw)
            )
    if hook_modules:
        _load_hook_module_names(hook_modules, config_path=config_path)


_HOOK_MODULE_OPTION = click.Option(
    ["--hook-module"],
    type=str,
    help="Path to a Python module that contains hook implementations.",
    multiple=True,
    default=(),
    is_eager=True,
    callback=_hook_module_callback,
)


def _parse_ignore(value: Any, _layer: str) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        msg = f"Expected a list of strings, got {value!r}."
        raise TypeError(msg)
    return [str(item) for item in value]


@hookimpl
def pytask_config_schema(schema: ConfigSchema) -> None:
    """Register common CLI and configuration options."""
    from _pytask.config.schema import CliOption  # noqa: PLC0415
    from _pytask.config.schema import Option  # noqa: PLC0415

    common_commands = ("build", "clean", "collect", "lock", "profile")
    schema.register(
        Option(
            "ignore",
            default=[],
            type=list,
            converter=_parse_ignore,
            help=(
                "A pattern to ignore files or directories. "
                "Refer to 'pathlib.Path.match' "
                "for more info."
            ),
            commands=common_commands,
            cli=CliOption(("--ignore",), multiple=True),
        ),
        Option(
            "editor_url_scheme",
            default="file",
            help=(
                "Use file, vscode, pycharm or a custom url scheme to add URLs to task "
                "ids to quickly jump to the task definition. "
                "Use no_link to disable URLs."
            ),
            commands=common_commands,
            cli=CliOption(("--editor-url-scheme",)),
        ),
        Option(
            "verbose",
            default=1,
            type=click.IntRange(0, 2),
            help="Set pytask verbosity: 0 = quiet, 1 = default, 2 = verbose.",
            commands=("build",),
            cli=CliOption(("-v", "--verbose")),
        ),
    )


@hookimpl(trylast=True)
def pytask_extend_command_line_interface(cli: click.Group) -> None:
    """Register general markers."""
    for command in (
        "build",
        "clean",
        "collect",
        "dag",
        "lock accept",
        "lock clean",
        "lock reset",
        "markers",
        "profile",
    ):
        target = get_command(cli, command)
        target.params.extend(
            (
                _CONFIG_OPTION,
                _NO_CONFIG_OPTION,
                _STRICT_CONFIG_OPTION,
                _OVERRIDE_OPTION,
                _HOOK_MODULE_OPTION,
                _PATH_ARGUMENT,
            )
        )
