The synthetic data is ready: 12 CSV files with about 27,300 rows, in `ai_value_dashboard_mock.zip`. The zip also holds the Python generator, a checking script and a short README. All the checks passed, and the four projects rank great, medium, low and negative on value captured.

## How the four projects came out

You asked for 5 divisions but only 4 projects, so I put Sales and Marketing on one shared project. I also chose which project got which value tier.

The middle two columns compare AI-supported tasks with holdout tasks (the 20% given no AI) in the AI period. The last column is a rough estimate from the checking script, not a formula the dashboard has to use.

| Project | Value tier | Hands-on time per task | Other signal | Estimated net value per month |
|---|---|---|---|---|
| Support Desk | Great | 38% lower | Retention 92% versus 85% | About $34,000 |
| New Customer Acquisition (Sales and Marketing) | Medium | 16% lower | Win rate 37% versus 30% | About $11,400 |
| Month-End Close (Finance Operations) | Low | 14% lower | Small drop in overtime | About $500 |
| Customer Portal Rebuild (Engineering) | Negative | No change | Rework 28% versus 9% | About minus $6,900 |

- **Support Desk estimate:** it counts a full year of subscription revenue for each extra customer retained, which is most of the $34,000.
- **Month-End Close:** tasks get faster but little money is saved.
- **Customer Portal Rebuild:** the loss comes mostly from higher contractor spend and overtime, plus the largest AI bill.

## Choices I made that you may want to change

- **Timeline:** twelve months, with six before AI (November 2025 to April 2026) and six with AI (May to October 2026).
- **Customer holdout:** Customer Support holds out whole customers, not single tickets, so retention can be compared between the two groups.
- **AI actually used:** 5% of AI-supported tasks are marked as not using AI. Holdout tasks never used it.
- **Untagged cloud charges:** 10% have no division or project, and the ledger books them to Engineering.
- **Carried-in deals:** 30 sales deals were opened in October 2025, before the data starts, so the first month has a normal sales workload.

The value tiers are settings near the top of `generate_synthetic_data.py`, so they are easy to change and re-run.

The data dictionary doc still describes 3 employees per division and 10 projects. Do you want me to update it to match this data?