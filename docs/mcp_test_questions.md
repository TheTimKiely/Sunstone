# Questions for checking the MCP server's tool choices

Thirty questions, phrased the way a CFO or a team lead might ask them, each with the tool the
model should call first and the inputs it should pass. Use them to check the model's choices
by hand: connect Claude to `sunstone mcp serve-http` (README, "Over HTTP: AI spend and value
answers"), ask each question in a new chat, and compare the first tool call with this list.

"Then" names a likely follow-up from the answer's `next_steps`, where one is expected. A team
is a division in the tools' inputs. The value questions are about the example company, which
is synthetic.

## Getting started

| # | Who | Question | First tool | Inputs |
| --- | --- | --- | --- | --- |
| 1 | Either | What can you help me with? | `get_started` | none |
| 2 | CFO | I've been asked to look at our AI programme. Where do I start? | `get_started` | goal: the question |

## Investigate spend

| # | Who | Question | First tool | Inputs |
| --- | --- | --- | --- | --- |
| 3 | CFO | What did we spend on AI last month? | `summarize_spend` | none (the defaults: last full month, by provider, EffectiveCost, AI) |
| 4 | CFO | Why did last month's AI bill jump? | `summarize_spend` | group_by: service. Then `get_spend_trend`, granularity day |
| 5 | Team lead | How much of our AI spend is Customer Support's? | `summarize_spend` | group_by: division |
| 6 | CFO | Which AI services are we paying for, and how much each? | `summarize_spend` | group_by: service |
| 7 | Team lead | What does code review cost us in AI? | `summarize_spend` | group_by: use_case |
| 8 | CFO | How is AI spend trending over the last six months? | `get_spend_trend` | none (the defaults: last 6 full months, monthly) |
| 9 | CFO | Show me AI spend week by week this quarter. | `get_spend_trend` | period: this quarter, granularity: week |
| 10 | CFO | What's our AI spend including the cloud services around it? | `summarize_spend` | scope: ai_and_supporting_cloud |
| 11 | Finance | What will the invoice say for November? | `summarize_spend` | period: November, cost_basis: BilledCost |
| 12 | CFO | How much spend isn't assigned to any team? | `summarize_spend` | group_by: division (the Untagged row) |
| 13 | CFO | How much did we spend per AI model? | `summarize_spend` | group_by: model, which is refused with the reason. Then group_by service |
| 14 | Finance | What would we have paid at list price? | `summarize_spend` | cost_basis: ListCost |

## Value creation

| # | Who | Question | First tool | Inputs |
| --- | --- | --- | --- | --- |
| 15 | CFO | What's the ROI on our AI tools? | `quantify_value` | none |
| 16 | CFO | Is AI worth it for Support? | `quantify_value` | team: Support |
| 17 | Team lead | Is AI actually making my team faster at ticket replies? | `compare_to_holdout` | use_case: ticket replies |
| 18 | Team lead | Does the coding assistant save engineers time compared with working without it? | `compare_to_holdout` | use_case: coding assistant |
| 19 | CFO | Which AI use cases pay for themselves, and which cost more than they save? | `quantify_value` | none |
| 20 | CFO | What's the payback on the code review assistant? | `quantify_value` | use_case: code review |
| 21 | Team lead | Did the invoice checking assistant catch more payment errors? | `compare_to_holdout` | use_case: invoice checking, measure: other_savings_per_piece |
| 22 | Team lead | How did support do with AI in Q3? | `compare_to_holdout` | use_case: support, which returns the two Support use cases to choose from |

## Value capture

| # | Who | Question | First tool | Inputs |
| --- | --- | --- | --- | --- |
| 23 | CFO | Are these savings real, or just on paper? | `compare_value_created_to_captured` | none |
| 24 | CFO | Did any of this hit the budget? | `compare_value_created_to_captured` | none |
| 25 | Team lead | We saved hours in Finance. Did overtime actually go down? | `compare_value_created_to_captured` | team: Finance |
| 26 | CFO | Where is the gap between the value we created and the money we saw? | `compare_value_created_to_captured` | none. Then `quantify_value` for the team with the largest gap |

## Trust and definitions

| # | Who | Question | First tool | Inputs |
| --- | --- | --- | --- | --- |
| 27 | CFO | How current is this data? | `check_data_freshness` | none |
| 28 | Finance | Where did that number come from? | `trace_result` | result_id: from the previous answer |
| 29 | CFO | What exactly do you mean by "capture rate"? | `get_metric_definition` | name: capture rate |
| 30 | Team lead | What's the difference between billed cost and effective cost? | `get_reference_document` | uri: sunstone://glossary (or `get_metric_definition`) |

## What to look for

- A question with no clear goal (1, 2) leads to `get_started` and an offer of the four paths.
- "ROI", "worth it" and "payback" (15, 16, 20) lead to `quantify_value`; "real" and "hit the
  budget" (23, 24) lead to `compare_value_created_to_captured`.
- A word that could mean two things (22: Support has two use cases) gets one short
  clarifying question, or the "did you mean" options, not a guess.
- After each answer, the model offers the result's `next_steps`.
- Every amount it quotes names its cost basis and currency.
