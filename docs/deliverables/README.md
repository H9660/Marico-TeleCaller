# Submission deliverables

Mapped to section 5 of the challenge brief (`docs/Marico_Candidate_Challenge (002).pdf`).

| Brief | Deliverable |
|---|---|
| A. Working prototype | The app itself: `README.md` to run it. Demo pages `/call`, `/orders` and `/reports`. Demo walkthrough: [demo-script.md](demo-script.md) |
| B. Product and technology architecture, and the roadmap to 5 lakh outlets a day | [B-architecture-and-scale.md](B-architecture-and-scale.md) |
| C. Business logic | [C-business-logic.md](C-business-logic.md) |
| D. Business impact assessment | [D-business-impact.md](D-business-impact.md) |
| E. Future roadmap | [E-future-roadmap.md](E-future-roadmap.md) |
| Solution presentation (at most 5 slides) | [slides/solution-presentation.pptx](slides/solution-presentation.pptx) ([PDF](slides/solution-presentation.pdf)) |
| Scalability approach (2–3 slides) | [slides/scalability-approach.pptx](slides/scalability-approach.pptx) ([PDF](slides/scalability-approach.pdf)) |

**Sources:** every figure in these documents and slides is labelled as measured, config, vendor
or assumption. The slides' speaker notes name their sources: the latency baseline, the
integration notes, the ADRs and the plan.

**Rebuilding the slides:** `docs/deliverables/slides/build-slides.js` needs `pptxgenjs` and the
theme helper. The PDFs were rendered with LibreOffice using metric-compatible stand-ins for
Cambria and Calibri; in PowerPoint the `.pptx` uses the real fonts.
