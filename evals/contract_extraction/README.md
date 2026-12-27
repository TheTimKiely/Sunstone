# Contract reading cases

Each folder is one contract used to measure how accurately a model reads contract terms.
`case.toml` says what the case tests and where the contract came from: some are fictional, and the
rest were already published by their owners, public bodies or the SEC.

## Cases 015 to 021: add the PDF yourself

These seven contracts were published as PDFs. They belong to other organizations, so this
repository links to them instead of copying them. To use one:

1. Open the address under `source` in its `case.toml`.
2. If `source` lists pages, save only those pages as a shorter PDF.
3. Name the file `contract.pdf` and put it in the case's folder. Git ignores it.

`case.toml` also gives the SHA-256 of the full file as first downloaded, so you can check that the
published file has not changed. None of the seven has a reviewed answer yet, so an evaluation
reports and skips them, with or without the PDF.
