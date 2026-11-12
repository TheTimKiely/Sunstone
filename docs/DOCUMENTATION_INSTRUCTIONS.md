Yes. There are tools that can inspect a Python codebase and automatically generate diagrams, including Mermaid diagrams.

For Sunstone, I'd distinguish three things:

1. Module dependency diagrams — which Python modules import other modules.
2. Database relationship diagrams — how your PostgreSQL tables relate through primary and foreign keys.
3. System architecture and data-flow diagrams — how ingestion, validation, storage, computation, and reporting fit together.

The first two can be generated fairly reliably from code and SQL. The third is harder because source code doesn't necessarily reveal the architectural intent, external systems, or business semantics.

For your project, I'd favor a combination of automated code analysis and AI-assisted architecture documentation rather than manually maintaining every diagram.

## The tools I'd recommend

1\. [Pyreverse](https://pylint.pycqa.org/en/stable/additional_tools/pyreverse/index.html?utm_source=chatgpt.com) — best for Python structure

Part of Pylint. Analyzes Python packages, classes, and dependencies and can generate Mermaid `.mmd` files directly. Established tooling and a good fit for PyCharm.

My pick

2\. [pg2mermaid](https://github.com/feinmann/pg2mermaid?utm_source=chatgpt.com) — best for PostgreSQL

Reads PostgreSQL schema dumps and produces Mermaid entity-relationship diagrams. Particularly useful for Sunstone's SQL-first schema.

3\. [MermaidGenerator](https://pypi.org/project/mermaidgenerator/?utm_source=chatgpt.com) — best for Python class documentation

Uses Python's abstract syntax tree to generate Markdown with embedded Mermaid class diagrams. A newer project, so I would treat it as an alternative to Pyreverse rather than my first choice.

## Try Pyreverse in Sunstone now

In the PyCharm terminal, from the repository root:

```
python -m pip install pylint
```

Then:

```
pyreverse -o mmd -p Sunstone src/sunstone
```

This should generate Mermaid package and class diagrams, typically named:

```
packages_Sunstone.mmd
classes_Sunstone.mmd
```

Pyreverse's current documentation explicitly supports Mermaid output through `-o mmd`.&#x20;

[image](https://www.google.com/s2/favicons?domain=https://pylint.pycqa.org\&sz=32)

Pylint 4.1.1 documentation



You can open these in a Mermaid-capable viewer or embed their contents in Markdown.

## What about the architecture and data flow?

This is where I'd use Codex, which can inspect the actual implementation and produce higher-level diagrams.

I'd give Codex this instruction:

Codex prompt

&#x20;Copy

Analyze the entire Sunstone repository and generate architecture documentation under `docs/diagrams/`. Create Mermaid diagrams for (1) system architecture, (2) actual data flows from CLI and ingestion through PostgreSQL to metrics, (3) PostgreSQL entity relationships, and (4) Python module dependencies. Derive all implemented relationships from source code, SQL migrations, and configuration. Clearly distinguish implemented functionality from planned architecture; do not invent integrations. Prefer automated extraction for package dependencies and SQL relationships. Generate `.mmd` files and a `docs/diagrams/README.md` explaining each diagram, its evidence sources, and how to regenerate it. Ensure all Mermaid syntax renders correctly.

My recommendation for Sunstone: Use Pyreverse for automatically generated Python diagrams, a PostgreSQL schema parser for database diagrams, and Codex for the higher-level architecture and data-flow documentation.

That gives you diagrams grounded in the actual implementation, while still allowing the conceptual model to describe capabilities you haven't built yet. The important distinction is that automatically generated diagrams show what the code does; architecture diagrams also need to explain why the system is designed that way.