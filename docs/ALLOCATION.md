# Cost allocation

Allocation means deciding which part of the company a charge belongs to, so spend can be
shown, and questioned, per division. Sunstone gives every charge a division, project and use
case in this order:

1. **Its own tags.** A charge whose `Tags` include `division` (and `project`, `use_case`)
   belongs there. Values are read in upper case, so Google Cloud's lowercase labels
   (`div-support`) match the IDs (`DIV-SUPPORT`).
2. **An allocation rule**, for a charge without a division tag: the first rule in
   `src/sunstone/config/allocation_rules.toml` that matches it, lowest priority number first.
3. **Untagged** otherwise. The charge is kept and shown as Untagged, never spread over
   divisions.

The view `sunstone.v_cost_allocated` applies these steps whenever it is read, so changing a
rule needs no reload of billing data. The code is `src/sunstone/cost_allocation.py`.

## Rules

A rule matches on any of FOCUS `ProviderName`, `SubAccountId`, `ServiceName` and a SQL
`LIKE` pattern on `ResourceId`; a match field left out matches anything, and a rule needs at
least one. It names a division and, optionally, a project and use case, and is in force from
`valid_from` until `valid_to` (UTC days, end not included). Each rule has a description saying
why it exists. A rule marked `is_shared_platform` covers tooling that serves the whole
company, such as the billing exports, so it can be shown apart from the division's own work.

After editing the file:

```powershell
sunstone allocation load-rules
```

loads it into `sunstone.allocation_rule`. Loading is repeatable: the table always ends up
holding exactly the file's rules.

## Coverage

```powershell
sunstone allocation coverage --from 2026-11 --to 2026-11
```

shows how much spend is allocated by tag, by rule, and left Untagged, per provider, on billed
cost and on usage before credits. The dashboard's How we worked this out page shows the same
figures for one billing month, on usage before credits (`metrics.allocation_coverage`). A
share is shown as n/a when credits or discounts make it meaningless, for example when credits
cancel a month's billed cost.

## From rules to tags

Rules are a fallback: someone has to keep them up to date as resources change. Tagging the
resources themselves, and activating the tags in billing, makes the bill carry the division.
See the [tagging guide](TAGGING_GUIDE.md).
