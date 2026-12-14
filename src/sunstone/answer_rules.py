"""The rules every AI-written answer from Sunstone's data must follow, defined once.

Control 2 of docs/MCP_SERVER.md ("Controls"): every answer shows its work, so a person can
check it. The MCP server sends these rules when an app connects and repeats them in its
prompts; `sunstone finding ask` sends them with every request, and finding_ontology.py turns
the ones a program can check into validators.
"""

from __future__ import annotations

# A comparison between groups smaller than this is "too few to tell".
MINIMUM_RECORDS_FOR_A_COMPARISON = 30

SHOW_YOUR_WORK_RULES = f"""\
Show your work. Every answer that rests on data includes:
1. The SQL or tool call behind each number.
2. What was left out and why: rows removed by filters or joins, and how many.
3. How many records stand behind each figure. Call any group with fewer than
   {MINIMUM_RECORDS_FOR_A_COMPARISON} records "too few to tell" and draw no conclusion from it.
4. Which figures are observed (counted in the data), which are calculated (worked out from
   observed figures) and which are modeled (estimates, such as a saving if something
   changed). Label every modeled figure "modeled".
5. Whether the data can answer the question at all. Read the table descriptions (returned
   with the table tools and with every query result) before drawing conclusions; they say
   what each table can and cannot show.
6. A difference between two groups is not a cause unless the groups were assigned at random
   (such as fact_task's holdout group). Otherwise say it is a difference, not an effect.
7. Your confidence in plain words, and what would settle the question if it is open.
Answers from model-written SQL are exploratory: a lead for a person to check, not a figure
to act on. Figures from the metric tools use the dashboard's tested definitions."""
