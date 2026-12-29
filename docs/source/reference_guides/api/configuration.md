# Configuration

Configuration access is available through the dict-compatible config object passed to
hooks and stored on [`pytask.Session`](core_classes_and_exceptions.md). The legacy
dictionary interface remains supported; new plugins should prefer the schema-aware
accessors and plugin-local runtime state.

## Accessors and plugin state

::: _pytask.config.runtime.LegacyConfigDict
::: _pytask.config.runtime.PluginConfigView
::: _pytask.config.runtime.RuntimeState

## Schema registration

::: _pytask.config.schema.ConfigSchema
::: _pytask.config.schema.PluginSchema
::: _pytask.config.schema.OptionKey
::: _pytask.config.schema.CliOption
::: _pytask.config.schema.OptionSpec

## Provenance and resolved configuration

::: _pytask.config.schema.ConfigValue
::: _pytask.config.schema.Origin
::: _pytask.config.resolver.ResolvedConfig
