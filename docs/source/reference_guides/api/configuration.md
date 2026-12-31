# Configuration

Configuration access is available through the dict-compatible `Config` object passed to
hooks and stored on [`pytask.Session`](core_classes_and_exceptions.md). `Config` is a
mutable compatibility view over the effective runtime values; `session.config.settings` is a
read-only view of the original resolved settings snapshot. `config.stash` holds a typed
process-local [`Stash`](utilities_and_typing.md#pytask.Stash) for derived plugin state.
Use `config[OPTION]` for the effective value and `config.settings[OPTION]` for the
original value. Use `config.get_value(OPTION, fallback)` when you need an isolated
copy or a fallback. It also includes defaults hidden from the legacy mapping.
`config.get_origin(OPTION)` returns the winning source. For the value together with
its source and earlier sources, use `config.get_config_value(OPTION)`.

## Accessors and plugin state

::: _pytask.config.runtime.Config
::: _pytask.config.runtime.Settings

## Schema registration

::: _pytask.config.schema.ConfigSchema
::: _pytask.config.schema.Option

## Provenance and resolved configuration

::: _pytask.config.schema.ConfigValue
::: _pytask.config.schema.Origin
::: _pytask.config.resolver.ResolvedConfig
