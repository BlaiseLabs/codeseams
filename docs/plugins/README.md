# Provider plug-ins

Providers are Python entry points in the `seams.models` group. They implement
the public types in `codeseams.models.api` and declare
`SEAMS_PROVIDER_API = PROVIDER_API_VERSION`. They also declare
`schema_support` as `schema`, `json`, or `none`, and `context_tokens` as a
positive whole number. `schema` enforces a JSON schema, `json` guarantees JSON
without schema enforcement, and `none` makes no JSON guarantee. The tested no-network example is
[`sample_provider/provider.py`](sample_provider/src/sample_provider/provider.py).

Install it with `pip install docs/plugins/sample_provider`, then `seams models
list` shows `sample`. Set `provider = "sample"` in a model table to use it.

A provider whose server names its model weights, as Ollama does with a digest,
can add an optional `digest()` method that returns that text or `None`.
`seams baseline` records it, and `seams check` refuses to compare with a
baseline whose digest differs unless `--allow-model-change` is passed.

Seams sends a provider several requests at once, up to `model_workers` in
`[tool.seams]` (4 by default), only when the provider says it can take them
with `concurrent_calls = True`. Such a provider keeps `last_usage` apart for
each thread, for example with `last_usage = ThreadUsage()` from
`codeseams.models.api` on the class, so one request never reports another's
tokens. A provider without `concurrent_calls`, or with it false, is asked one
request at a time.
