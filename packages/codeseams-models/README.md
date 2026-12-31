# codeseams-models

## Purpose

Load model providers and check JSON model answers.

## Install

It comes with `codeseams`, so if you have that you have this. To get only this part, install it from the repository.

```
pip install "codeseams-models @ git+https://github.com/BlaiseLabs/codeseams#subdirectory=packages/codeseams-models"
```

It needs `tomli>=2.0; python_version < '3.11'`.

## What it offers

- `codeseams.model_rules.cost_cap` gives `CostCap`, `CostCapReached`, `CostCapUnpriced`, `add_option`, `capped`
- `codeseams.model_rules.forecast` gives `Ask`, `EstimateShown`, `Forecaster`, `OneModel`, `before`, `duration`, `forecasting`, `only`, `text_tokens`
- `codeseams.model_rules.key_guard` gives `HiddenKeys`, `hide_key_shapes`, `key_variables`, `mask_config`, `remember_variables`, `scrub`
- `codeseams.model_rules.model_calls` gives `in_order`, `workers_of`
- `codeseams.model_rules.model_change` gives `gate`
- `codeseams.model_rules.model_groups` gives `CallGroups`, `group_configs`
- `codeseams.model_rules.model_marks` gives `MARKS_FILE`, `is_unreliable`, `model_label`, `record`
- `codeseams.model_rules.model_names` gives `STEPS`, `entry`, `label`, `lines`, `read_back`, `safe_name`, `unknown`
- `codeseams.model_rules.prices` gives `price_for`
- `codeseams.model_rules.runtime` gives `PythonMissing`, `find_python`, `python_or_empty`, `readable`, `restore_library_path`
- `codeseams.model_rules.settings` gives `Settings`, `SettingsError`, `load_settings`
- `codeseams.model_rules.spend` gives `LEDGER_FILE`, `Ledger`, `Limits`, `Meter`, `SpendNotKept`, `TokenLimitReached`, `WHERE`, `active`, `metered`
- `codeseams.model_rules.usage` gives `Counted`, `Usage`
- `codeseams.models` gives `MissingKey`, `Model`, `ModelError`, `ModelTimeout`, `UnusableAnswer`, `ask_json`, `load`
- `codeseams.models.answer_check` gives `Check`, `checked_answer`
- `codeseams.models.api` gives `Message`, `PROVIDER_API_VERSION`, `Usage`
- `codeseams.models.registry` gives `providers`
