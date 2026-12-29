# Configuration

Configuration access is available through the dict-compatible `Config` object passed to
hooks and stored on [`pytask.Session`](core_classes_and_exceptions.md). `Config` is a
mutable compatibility view over the effective runtime values; `session.settings` is a
read-only view of the original resolved settings snapshot. `config.stash` holds a typed
process-local [`Stash`](utilities_and_typing.md#pytask.Stash) for derived plugin state.
New plugins should prefer the schema-aware accessors and `config.stash`.

## Accessors and plugin state

::: _pytask.config.runtime.Config
::: _pytask.config.runtime.Settings

## Schema registration

::: _pytask.config.schema.ConfigSchema
::: _pytask.config.schema.PluginSchema
::: _pytask.config.schema.Option
::: _pytask.config.schema.CliOption
::: _pytask.config.schema.OptionSpec

## Provenance and resolved configuration

::: _pytask.config.schema.ConfigValue
::: _pytask.config.schema.Origin
::: _pytask.config.resolver.ResolvedConfig
