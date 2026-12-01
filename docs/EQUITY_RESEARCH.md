# Public equity research workspace

The pilot now offers a separate **Public equity research** workspace type. It reuses authenticated
access, deal-scoped encrypted upload, parsing, durable chunks, and the offline hybrid retriever.
It does **not** reuse the synthetic M&A analysis run. Create an equity workspace, enter the company
and workspace as-of date, upload that company's public filings or earnings materials in Documents,
then open Equity research.

For a first local walkthrough, upload the fictional
`data/fixtures/equity/aster_cloud_public_demo.txt` into a new Aster Cloud equity workspace.

The research page presents source excerpts for business model, growth, profitability, cash and
balance sheet, risks/outlook, and valuation inputs. It also supports a free-text evidence search
and an auditable Markdown working-paper export. Every excerpt retains document, chunk and available
page/sheet/section location. Unmatched topics remain evidence gaps. No AI provider or network
access is needed. The token-hash embedding model is deterministic and intended for local pilots;
all matches require a lexical signal, and a match is only a lead for analyst verification.

An optional valuation scenario accepts analyst-entered price, diluted shares, debt, cash and flow
metrics (all amounts and shares in millions). Deterministic formulas show market capitalization,
enterprise value, EV/revenue, EV/EBITDA, P/E, free cash flow and FCF yield when inputs exist.
Unknown inputs remain uncalculated; nonpositive denominators do not produce multiples. The
scenario is not saved into the working paper and its inputs are not verified by the app.

**Boundary:** this is a functional, local, public-document research workbench. It does not fetch
live filings, prices, consensus estimates or peer data. It does not extract authoritative financial
facts, reconcile accounting periods, perform a sourced valuation, or issue ratings/target prices. Review
company identity, period, unit, accounting basis, and source authority before using an excerpt.
Do not present the working paper as a verified equity research report.

API (authenticated and scoped to an equity workspace):

- `GET /pilot/deals/{id}/equity-research/brief`
- `POST /pilot/deals/{id}/equity-research/search` with `{ "question": "..." }`
- `POST /pilot/deals/{id}/equity-research/scenario` with user-supplied finance inputs
- `GET /pilot/deals/{id}/equity-research/export.md`

The export records `equity_working_paper_exported` in the workspace audit log. Standard document
upload permissions and validation apply. A normal M&A workspace cannot call these endpoints;
the synthetic M&A run endpoint rejects equity workspaces.
