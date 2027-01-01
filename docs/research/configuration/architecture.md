# Configuration decisions

Plugins declare `Option[T]` once and register it in `pytask_register_config_options`.
The canonical string identifies the option across processes and config files. The
declaration gives the type checker the value type at each read and write. A
single-argument converter returns that value type. Scalar `str`, `int`, `float` and
`bool` defaults infer a converter (booleans use strict parsing); other defaults require
an explicit converter. An explicit `None` is passed to the converter, while a `None`
default bypasses conversion during the default layer. Nullable inputs therefore need a
converter that handles `None`.

The schema compiles declarations and legacy Click parameters into the same registry.
Registration checks ownership and collisions before the schema freezes. A plugin may
expose CLI flags by including `click.Option` metadata. Discovery must run before the
final CLI parse so local hooks can contribute options.

CLI commands and Python builds construct a `ConfigInvocation`. Resolution tracks the
winning value, shadowed origins, unknown keys and diagnostics. Overrides carry explicit
operations so ordinary Python values cannot become instructions. Inspection commands
redact secret values and share validation with builds.

The private settings snapshot retains the resolved values. `Config` isolates mutable
hook values from that snapshot and translates aliases on access. An alias and its
canonical key share one entry. Derived objects such as a detected executable belong in
`config.stash` so they cannot overwrite the original value or its origin.

The mutable resolution result remains internal to resolution and inspection. Keeping
diagnostics separate lets hooks update their effective values without changing the
explanation of what the user supplied.
