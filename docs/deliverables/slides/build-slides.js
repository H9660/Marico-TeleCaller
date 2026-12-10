// Builds the two M15 decks: the 5-slide solution presentation and the 3-slide scalability approach.
// Figures come from docs/deliverables (B, D) and docs/implementation/m11-latency-baseline.md.
const pptxgen = require("pptxgenjs");
const fs = require("fs");
const path = require("path");
const { applyTheme } = require(process.env.APPLY_THEME);

const OUT = process.argv[2];
const THEME = {
  name: "GT Telecalling",
  headFontFace: "Cambria",
  bodyFontFace: "Calibri",
  colors: {
    dk1: "14263A", lt1: "FFFFFF", dk2: "0B5CAD", lt2: "EFF3F7",
    accent1: "0B5CAD", accent2: "166344", accent3: "D9732B", accent4: "485C72",
    accent5: "90B4DA", accent6: "A32933", hlink: "0B5CAD", folHlink: "485C72",
  },
};
const HEX = THEME.colors;

function newDeck(title) {
  const pres = new pptxgen();
  pres.layout = "LAYOUT_WIDE"; // 13.333 x 7.5
  pres.theme = { headFontFace: THEME.headFontFace, bodyFontFace: THEME.bodyFontFace };
  pres.title = title;
  pres.author = "Hussain Lohawala";
  const C = pres.SchemeColor;
  pres.defineSlideMaster({
    title: "DARK_TITLE",
    background: { color: C.text1 },
    objects: [
      { placeholder: { options: { name: "title", type: "title", x: 0.7, y: 1.35, w: 11.9, h: 1.7, fontSize: 40, bold: true, color: C.background1, valign: "bottom", align: "left", fontFace: THEME.headFontFace }, text: "" } },
      { placeholder: { options: { name: "body", type: "body", x: 0.7, y: 3.15, w: 11.0, h: 0.8, fontSize: 18, color: C.accent5, valign: "top" }, text: "" } },
    ],
  });
  // The title slide with the demo video beside the title.
  pres.defineSlideMaster({
    title: "DARK_TITLE_MEDIA",
    background: { color: C.text1 },
    objects: [
      { placeholder: { options: { name: "title", type: "title", x: 0.7, y: 0.75, w: 6.2, h: 2.3, fontSize: 36, bold: true, color: C.background1, valign: "bottom", align: "left", fontFace: THEME.headFontFace }, text: "" } },
      { placeholder: { options: { name: "body", type: "body", x: 0.7, y: 3.15, w: 6.2, h: 0.8, fontSize: 18, color: C.accent5, valign: "top" }, text: "" } },
    ],
  });
  pres.defineSlideMaster({
    title: "CONTENT",
    background: { color: C.background1 },
    margin: [0.5, 0.6, 0.6, 0.6],
    objects: [
      { placeholder: { options: { name: "title", type: "title", x: 0.6, y: 0.35, w: 12.1, h: 0.95, fontSize: 30, bold: true, color: C.text1, valign: "middle", align: "left", fontFace: THEME.headFontFace }, text: "" } },
      { text: { text: "GT Telecalling Agent  ·  Marico General Trade challenge  ·  synthetic data", options: { x: 0.6, y: 7.0, w: 9, h: 0.3, fontSize: 10, color: C.accent4 } } },
    ],
    slideNumber: { x: 12.3, y: 7.0, w: 0.5, h: 0.3, fontSize: 10, color: C.accent4, align: "right" },
  });
  return { pres, C };
}

function box(slide, C, name, x, y, w, h, title, sub, fill, textColor) {
  slide.addShape("roundRect", {
    objectName: name, x, y, w, h, rectRadius: 0.12,
    fill: { color: fill || C.background2 }, line: { color: fill || C.background2 },
  });
  slide.addText(
    [
      { text: title, options: { bold: true, fontSize: 15, color: textColor || C.text1, breakLine: !!sub } },
      ...(sub ? [{ text: sub, options: { fontSize: 12, color: textColor || C.accent4 } }] : []),
    ],
    { objectName: name + " text", x: x + 0.1, y, w: w - 0.2, h, valign: "middle", align: "center", isTextBox: true, margin: 0.05 }
  );
}

function arrow(slide, C, name, x, y, w, h, both, reverse) {
  const heads = reverse ? { beginArrowType: "triangle" } : { endArrowType: "triangle", ...(both ? { beginArrowType: "triangle" } : {}) };
  slide.addShape("line", { objectName: name, x, y, w, h, line: { color: C.accent4, width: 1.75, ...heads } });
}

// A small label above a content slide's title, naming what the brief asks for.
function kicker(slide, C, text) {
  slide.addText(text, { objectName: "Section label", x: 0.7, y: 0.18, w: 8.0, h: 0.3, fontSize: 12, bold: true, color: C.accent1, charSpacing: 2, isTextBox: true, margin: 0 });
}

function stat(slide, C, name, x, y, w, value, label, valueColor, labelColor) {
  slide.addText(value, { objectName: name + " value", x, y, w, h: 0.8, fontSize: 40, bold: true, color: valueColor, fontFace: THEME.headFontFace, isTextBox: true, margin: 0 });
  slide.addText(label, { objectName: name + " label", x, y: y + 0.8, w, h: 0.7, fontSize: 14, color: labelColor, valign: "top", isTextBox: true, margin: 0 });
}

// --- Deck 1: solution presentation (5 slides) --------------------------------------------------

async function solutionDeck() {
  const { pres, C } = newDeck("GT Telecalling Agent: solution presentation");
  pres.addSection({ title: "Solution" });

  // 1. Title and headline results
  let s = pres.addSlide({ masterName: "DARK_TITLE_MEDIA", sectionTitle: "Solution" });
  s.addText("An AI sales representative that calls, recommends and takes the order", { placeholder: "title" });
  s.addText([
    { text: "Marico General Trade telecalling agent · working prototype", options: { breakLine: true } },
    { text: "Hussain Lohawala · Roll no. 2025201052", options: { bold: true, color: C.background1 } },
  ], { placeholder: "body" });
  s.addText("Demo video · 8 min 20 s · demo.mp4", {
    objectName: "Demo caption", x: 7.3, y: 3.85, w: 5.33, h: 0.35, fontSize: 12, color: C.accent5, isTextBox: true, margin: 0,
  });
  const stats = [
    ["9", "voice orders, in Hindi, English, Gujarati and Bengali"],
    ["10", "Indian languages; the call switches on the same reply"],
    ["20", "backend tools: the model proposes, code decides"],
    ["995", "automated tests, run in CI on every change"],
  ];
  stats.forEach(([v, l], i) => stat(s, C, `Headline ${i + 1}`, 0.7 + i * 3.05, 4.7, 2.75, v, l, C.background1, C.accent5));
  s.addNotes("Sources: voice orders and languages from the call database (2026-12-10); 10 languages from spike S2 (docs/integrations/sarvam.md); 20 tools in backend/app/agent/tools.py; 995 tests from the regression gate (2026-12-10). Language switching: speech recognition detects each sentence's language (measured on all 10 and Hinglish) and the reply follows in the same turn (ADR-015 amendments, 2026-12-10).");

  // 2. Architecture
  s = pres.addSlide({ masterName: "CONTENT", sectionTitle: "Solution" });
  s.addText("One voice gateway, one backend that owns every decision", { placeholder: "title" });
  kicker(s, C, "SOLUTION ARCHITECTURE");
  const row = 1.8, h = 1.15, w = 2.1, xs = [0.6, 3.15, 5.7, 8.25, 10.8];
  const top = [
    ["Retailer", "phone (Twilio / Exotel) or browser (WebRTC)"],
    ["Voice gateway", "buffering, turn detection, barge-in"],
    ["Sarvam speech", "streaming STT, language per sentence; TTS out"],
    ["Agent orchestrator", "turns, tools, guardrails, sentiment, language"],
    ["Language model", "Claude Haiku 5.5, swappable"],
  ];
  top.forEach(([t, sub], i) => box(s, C, `Pipeline ${i + 1}`, xs[i], row, w, h, t, sub, i === 3 ? C.accent1 : C.background2, i === 3 ? C.background1 : null));
  for (let i = 0; i < 4; i++) arrow(s, C, `Pipeline arrow ${i + 1}`, xs[i] + w, row + h / 2, xs[i + 1] - xs[i] - w, 0, true);
  box(s, C, "Business modules", 5.7, 3.75, 4.65, 1.1, "Business modules", "retailers · catalogue · inventory · units · recommendations · orders · follow-ups");
  arrow(s, C, "Orchestrator to modules", 9.3, row + h, 0, 3.75 - row - h);
  box(s, C, "PostgreSQL", 5.7, 5.5, 2.1, 0.9, "PostgreSQL", "workbook data, state");
  box(s, C, "OMS adapter", 8.25, 5.5, 2.1, 0.9, "Distributor OMS", "structured order record");
  arrow(s, C, "Modules to database", 6.75, 4.85, 0, 0.65);
  arrow(s, C, "Modules to OMS", 9.3, 4.85, 0, 0.65);
  box(s, C, "Campaign worker", 0.6, 3.75, 4.65, 1.1, "Campaign worker", "who to call, when, retries and callbacks");
  arrow(s, C, "Worker to retailer", 1.65, row + h, 0, 3.75 - row - h, false, true);
  s.addText("The model proposes. The backend decides identity, stock, prices, confirmation and submission.", {
    objectName: "Principle", x: 10.8, y: 3.75, w: 2.1, h: 2.65, fontSize: 15, italic: true, color: C.accent1, valign: "top", isTextBox: true, margin: 0,
  });
  s.addNotes("One deployable (modular monolith, ADR-010). The same gateway test suite runs against the browser, Twilio, Exotel and fake transports (ADR-017). Tool arguments never carry the retailer or distributor ID; the backend takes them from the call session (ADR-001, ADR-003). Language: speech recognition reports the language of every sentence; the model replies in it and marks the reply; the backend checks the language can be spoken and moves the voice and the recogniser on that same reply (ADR-015 amendments, 2026-12-10). No extra model call.");

  // 3. Stack
  s = pres.addSlide({ masterName: "CONTENT", sectionTitle: "Solution" });
  s.addText("A stack chosen for Indian languages, control and cost", { placeholder: "title" });
  kicker(s, C, "TECHNOLOGY STACK");
  const head = (t) => ({ text: t, options: { bold: true, color: C.background1, fill: { color: C.accent1 } } });
  const rows = [
    [head("Layer"), head("Choice"), head("Why")],
    ["Voice interface", "Browser WebRTC (Pipecat, TURN); phone via Twilio or Exotel", "One gateway, transports interchangeable"],
    ["Speech to text", "Sarvam saaras:v4, streaming, auto language, code-mix", "10 languages detected per sentence; English kept in Latin"],
    ["Text to speech", "Sarvam bulbul:v4-flash, streaming", "Native voices; first audio in about 0.13 s"],
    ["Language model", "Claude Haiku 5.5 with prompt caching", "Tool use; 75% cheaper with caching; provider switch"],
    ["Conversation logic", "Orchestrator, 20 tools, guardrails, sentiment tracker", "Business rules enforced in code, not prompts"],
    ["Recommendations", "Deterministic rules over history and live stock", "Explainable, testable, never out of stock"],
    ["Application", "Python 3.12, FastAPI; one modular monolith", "One deployable; each module owns its tables"],
    ["Data and integration", "PostgreSQL 16, SQLAlchemy, Alembic; OMS adapter", "Each order placed once, even on retries"],
    ["Operator screens", "Browser pages: call workspace, orders, reports", "Every call, order and trace visible live"],
    ["Delivery", "Docker Compose; GitHub Actions CI (995 tests, lint, build)", "Every change tested before it merges"],
  ];
  s.addTable(rows, {
    objectName: "Stack table", x: 0.6, y: 1.5, w: 12.1, colW: [2.4, 5.2, 4.5],
    fontSize: 13, color: C.text1, fontFace: THEME.bodyFontFace, valign: "middle",
    border: { type: "solid", pt: 0.75, color: HEX.lt2 }, rowH: 0.47,
  });
  s.addNotes("Details and alternatives: docs/deliverables/B-architecture-and-scale.md section 1; ADR-017 (transport), ADR-019 (model switch), ADR-020 (Sarvam), ADR-006 (recommendations), ADR-005 and ADR-016 (orders). TTS first audio p50 127 ms (m11-latency-baseline.md). Caching -75% (docs/integrations/aicredits.md).");

  // 4. Integrations
  s = pres.addSlide({ masterName: "CONTENT", sectionTitle: "Solution" });
  s.addText("Four integrations, each behind an adapter that can be swapped", { placeholder: "title" });
  kicker(s, C, "KEY INTEGRATIONS");
  const cards = [
    ["Distributor order system", "A structured order record (items, billing price, confirmation, call). Every submission carries an idempotency key, so a retry never places it twice. Mock until the real schema is shared."],
    ["Inventory and catalogue", "Workbook loaded into PostgreSQL. The retailer's own distributor stock is checked before every suggestion and every read-back."],
    ["Telephony", "Browser WebRTC with a TURN relay for the demo; Twilio or Exotel media streams for phone. Per-call tokens and signed webhooks."],
    ["Speech and model", "Sarvam streaming speech in and out. A provider-agnostic model interface: Gemini, OpenAI, Anthropic or a small local model by configuration."],
  ];
  cards.forEach(([t, body], i) => {
    const cx = 0.6 + (i % 2) * 6.15, cy = 1.6 + Math.floor(i / 2) * 2.6;
    s.addShape("roundRect", { objectName: `Integration card ${i + 1}`, x: cx, y: cy, w: 5.95, h: 2.35, rectRadius: 0.12, fill: { color: C.background2 }, line: { color: C.background2 } });
    s.addShape("ellipse", { objectName: `Integration badge ${i + 1}`, x: cx + 0.3, y: cy + 0.3, w: 0.6, h: 0.6, fill: { color: C.accent1 }, line: { color: C.accent1 } });
    s.addText(String(i + 1), { objectName: `Integration number ${i + 1}`, x: cx + 0.3, y: cy + 0.3, w: 0.6, h: 0.6, fontSize: 18, bold: true, color: C.background1, align: "center", valign: "middle", isTextBox: true, margin: 0 });
    s.addText(t, { objectName: `Integration title ${i + 1}`, x: cx + 1.1, y: cy + 0.3, w: 4.6, h: 0.6, fontSize: 20, bold: true, color: C.text1, valign: "middle", fontFace: THEME.headFontFace, isTextBox: true, margin: 0 });
    s.addText(body, { objectName: `Integration body ${i + 1}`, x: cx + 0.3, y: cy + 1.05, w: 5.35, h: 1.2, fontSize: 16, color: C.accent4, valign: "top", isTextBox: true, margin: 0 });
  });
  s.addNotes("Contract notes written from official docs before any code: docs/integrations/ (sarvam, twilio, exotel, webrtc, anthropic, aicredits). OMS: ADR-016, plan D-3 open. Phone: built and tested; live Twilio call pending an upgraded account (plan M13).");

  // 5. Trust: guardrails, reliability, measurement
  s = pres.addSlide({ masterName: "CONTENT", sectionTitle: "Solution" });
  s.addText("Built to be trusted with real orders, at a fraction of the cost", { placeholder: "title" });
  kicker(s, C, "RELIABILITY AND COST");
  const kpis = [
    ["2.84 s", "median reply after the retailer stops speaking (target 2.5 s; the model is 88% of it)"],
    ["0.4 s", "to stop speaking when the retailer interrupts"],
    ["-75%", "model cost per conversation with prompt caching"],
    ["Rs 17", "an order, against an estimated Rs 47-76 for a human telecaller"],
  ];
  kpis.forEach(([v, l], i) => stat(s, C, `Measure ${i + 1}`, 0.6, 1.45 + i * 1.32, 4.2, v, l, i === 3 ? C.accent2 : C.accent1, C.accent4));
  const rules = [
    "An order is placed only after a full read-back and a clear, calm yes to that exact version",
    "Each order is submitted exactly once, even if the call drops or the order system times out",
    "Upset retailers get an apology and no selling; abuse closes the call and alerts a person",
    "Disconnects, model failures and unanswered submissions each have a tested path",
    "Reports and a full trace of any call from a single ID",
  ];
  s.addShape("roundRect", { objectName: "Guarantees panel", x: 5.3, y: 1.6, w: 7.4, h: 5.0, rectRadius: 0.12, fill: { color: C.background2 }, line: { color: C.background2 } });
  s.addText(rules.map((r, i) => ({ text: r, options: { bullet: true, breakLine: i < rules.length - 1 } })), {
    objectName: "Guarantees", x: 5.65, y: 1.9, w: 6.8, h: 4.5, fontSize: 19, color: C.text1, valign: "middle", paraSpaceAfter: 16, isTextBox: true, margin: 0,
  });
  s.addNotes("Latency: docs/implementation/m11-latency-baseline.md (183 voice turns). Barge-in: gateway stop 0-1 ms plus Sarvam speech-start detection p50 ~0.4 s (spike S2). Caching: docs/integrations/aicredits.md. Guarantees: ADR-004, ADR-005, ADR-013, ADR-018, plan M12, M14. Rs 17 an order: Rs 5.2 a connected order call at an assumed 30% conversion (B section 4, D section 6). Human comparison (estimate): a telecaller completes about 80 conversations a day (D section 2, assumption) at an assumed fully loaded cost of Rs 25,000-40,000 a month (salary, seat, supervision, phone line; replace with Marico's figure), so Rs 1,140-1,820 a day, Rs 14-23 a connected call and Rs 47-76 an order at the same 30% conversion. The agent stays cheaper per order while at least 7-11% of connected calls end in an order. Rs 5.2 a call leaves out fixed costs (servers, the team, call review, compliance) and ringing time on unanswered calls.");

  // 6. Application demo: the video on its own slide, as the owner placed it (2026-12-10).
  // The demo video (960 x 540, 8 min 20 s), with the call workspace as its cover. A PDF
  // cannot play it, so the PDF gets the cover image only.
  s = pres.addSlide({ masterName: "CONTENT", sectionTitle: "Solution" });
  s.addText("APPLICATION DEMO", {
    objectName: "Title", x: 0.6, y: 0.2, w: 12.1, h: 0.7, fontSize: 30, bold: true, color: C.text1,
    fontFace: THEME.headFontFace, align: "center", valign: "middle", isTextBox: true, margin: 0,
  });
  const cover = fs.readFileSync(path.join(__dirname, "..", "..", "images", "call-workspace.png"));
  const frame = { objectName: "Demo video", x: 1.534, y: 0.969, w: 10.506, h: 5.914 };
  if (process.env.FOR_PDF) {
    // LibreOffice would put the whole video inside the PDF.
    s.addImage({ ...frame, data: "image/png;base64," + cover.toString("base64") });
  } else {
    s.addMedia({ ...frame, type: "video", path: path.join(__dirname, "demo.mp4"), cover: "data:image/png;base64," + cover.toString("base64") });
  }
  s.addNotes("The demo recording: docs/deliverables/slides/demo.mp4.");

  const file = path.join(OUT, "solution-presentation.pptx");
  await pres.writeFile({ fileName: file });
  await applyTheme(file, THEME);
  return file;
}

// --- Deck 2: scalability approach (3 slides) ---------------------------------------------------

async function scaleDeck() {
  const { pres, C } = newDeck("GT Telecalling Agent: scalability approach");
  pres.addSection({ title: "Scalability" });

  // 1. Capacity math
  let s = pres.addSlide({ masterName: "CONTENT", sectionTitle: "Scalability" });
  s.addText("5 lakh outlets a day is 1,400 to 3,500 live conversations", { placeholder: "title" });
  s.addText("Scalability approach · Hussain Lohawala · Roll no. 2025201052", {
    objectName: "Byline", x: 0.7, y: 1.12, w: 7.2, h: 0.3, fontSize: 14, color: C.accent4, isTextBox: true, margin: 0,
  });
  s.addChart(
    pres.charts.BAR,
    [
      { name: "5 lakh attempts a day", labels: ["Average", "Peak (x1.5)"], values: [1400, 2100] },
      { name: "5 lakh connected a day", labels: ["Average", "Peak (x1.5)"], values: [2330, 3500] },
    ],
    {
      objectName: "Concurrency chart", x: 0.6, y: 1.5, w: 7.2, h: 5.2, barDir: "col", barGrouping: "clustered",
      chartColors: [HEX.accent5, HEX.accent1], showTitle: true, title: "Concurrent conversations", titleFontSize: 16,
      titleColor: HEX.dk1, titleFontFace: "+mn-lt", showValue: true, dataLabelPosition: "outEnd", dataLabelFontSize: 13,
      dataLabelColor: HEX.dk1, dataLabelFontFace: "+mn-lt", showLegend: true, legendPos: "b", legendFontSize: 13,
      legendFontFace: "+mn-lt", catAxisLabelColor: HEX.accent4, valAxisLabelColor: HEX.accent4, catAxisLabelFontSize: 13,
      valAxisLabelFontSize: 12, catAxisLabelFontFace: "+mn-lt", valAxisLabelFontFace: "+mn-lt",
      valGridLine: { color: HEX.lt2, size: 0.75 }, catGridLine: { style: "none" },
    }
  );
  const facts = [
    ["17.4", "call attempts a second over an 8-hour window"],
    ["134 s", "median connected call, measured on live voice calls"],
    ["195-325", "model requests a second at that load"],
    ["Rs 15.6-26 lakh", "a day at full scale, for 90,000-1.5 lakh orders at 30% conversion"],
  ];
  facts.forEach(([v, l], i) => stat(s, C, `Capacity fact ${i + 1}`, 8.4, 1.45 + i * 1.32, 4.3, v, l, i === 3 ? C.accent2 : C.accent1, C.accent4));
  s.addNotes("Arithmetic in docs/deliverables/B-architecture-and-scale.md section 4. Assumptions: 8-hour window, 60% answer rate, 1.5 peak factor. Measured: call length (19 voice calls), 8.5 turns per order call, about 2.2 model steps per turn. The target can mean attempts or connected calls (decision D-14), so both are shown. Daily cost: 5 lakh attempts at a 60% answer rate is 3 lakh connected calls x Rs 5.2 = Rs 15.6 lakh; 5 lakh connected calls x Rs 5.2 = Rs 26 lakh. Orders: 30% of 3-5 lakh connected calls (assumed conversion). Rs 5.2 is the cost of an order call (2.75 min), so it is an upper bound for shorter calls.");

  // 2. Step-by-step plan
  s = pres.addSlide({ masterName: "CONTENT", sectionTitle: "Scalability" });
  s.addText("Five steps from one distributor to 5 lakh retailers a day", { placeholder: "title" });
  const th = (t) => ({ text: t, options: { bold: true, color: C.background1, fill: { color: C.accent1 } } });
  const step = (n) => ({ text: n, options: { bold: true, color: C.accent1 } });
  const gate = (t) => ({ text: t, options: { color: C.accent2, bold: true } });
  const plan = [
    [th("Step"), th("When"), th("Scale"), th("What gets built or connected"), th("Move on when")],
    [step("1. Ready"), "Weeks 1-4", "Test calls only", "One distributor's order system and stock feed; carrier numbers with consent; DND check; enterprise speech and model trials", gate("Test orders are accepted by the real order system")],
    [step("2. Shadow"), "Weeks 5-6", "Human calls", "The agent listens to telecallers' calls and proposes the order without speaking", gate("Its proposed orders match what the human captured")],
    [step("3. Pilot"), "Weeks 7-14", "1 region, 1-2 languages, 1,000 to 5,000 a day", "Live calls against a matched group of human telecallers; supervisors watch the Reports page", gate("Conversion and order value match the human group; complaints no higher")],
    [step("4. Expand"), "Months 4-6", "5-6 languages, about 50,000 a day", "Distributor feeds region by region; horizontal voice gateways; managed queue by region and language; replies under 2.5 s", gate("Each new language and region holds the pilot's results")],
    [step("5. National"), "Months 7-12", "All languages, 5 lakh a day", "Every distributor connected; speech capacity planned per language and calling window; a second speech provider", gate("Ongoing: weekly review of sampled calls; alerts on conversion and complaints")],
  ];
  s.addTable(plan, {
    objectName: "Scale plan", x: 0.6, y: 1.45, w: 12.1, colW: [1.35, 1.25, 2.3, 4.2, 3.0],
    fontSize: 12, color: C.text1, fontFace: THEME.bodyFontFace, valign: "middle",
    border: { type: "solid", pt: 0.75, color: HEX.lt2 }, rowH: [0.42, 0.88, 0.88, 0.88, 0.88, 0.88],
  });
  s.addText("Timings are indicative, except the 6-8 week pilot. Each step starts only when the one before has met its condition.", {
    objectName: "Plan note", x: 0.6, y: 6.45, w: 12.1, h: 0.3, fontSize: 12, italic: true, color: C.accent4, isTextBox: true, margin: 0,
  });
  s.addNotes("Plan: docs/deliverables/E-future-roadmap.md section 6 (shadow, a 6-8 week pilot with a matched control group, expansion when results hold) and B-architecture-and-scale.md section 5 (scale at each phase). Week and month figures other than the pilot are indicative assumptions, not commitments. Gates compare against the human control group rather than fixed thresholds, because Marico's current conversion and order value are not known to us.");

  // 3. Languages, geographies and cost
  s = pres.addSlide({ masterName: "CONTENT", sectionTitle: "Scalability" });
  s.addText("Languages and regions are configuration; capacity is the risk", { placeholder: "title" });
  const points = [
    ["Languages", "One pipeline serves all ten. Each sentence's language is detected and the reply switches on the same turn, with no extra model call."],
    ["Regions", "Calling windows, distributors and stock are modelled per retailer: a new region is data, a telephony route and its distributors' feeds."],
    ["Main risk: vendor capacity", "Thousands of live speech streams and 195-325 model requests a second need enterprise limits, not yet confirmed. A second speech provider covers outages."],
    ["Compliance", "The do-not-call flag already stops a call. At scale, the DND registry, consent, recording and carrier rules join that check."],
  ];
  points.forEach(([t, body], i) => {
    const py = 1.45 + i * 1.32;
    s.addShape("ellipse", { objectName: `Point badge ${i + 1}`, x: 0.6, y: py, w: 0.6, h: 0.6, fill: { color: C.accent1 }, line: { color: C.accent1 } });
    s.addText(String(i + 1), { objectName: `Point number ${i + 1}`, x: 0.6, y: py, w: 0.6, h: 0.6, fontSize: 18, bold: true, color: C.background1, align: "center", valign: "middle", isTextBox: true, margin: 0 });
    s.addText(t, { objectName: `Point title ${i + 1}`, x: 1.4, y: py, w: 5.0, h: 0.5, fontSize: 20, bold: true, color: C.text1, fontFace: THEME.headFontFace, isTextBox: true, margin: 0 });
    s.addText(body, { objectName: `Point body ${i + 1}`, x: 1.4, y: py + 0.45, w: 5.0, h: 0.8, fontSize: 14, color: C.accent4, valign: "top", isTextBox: true, margin: 0 });
  });
  s.addChart(
    pres.charts.BAR,
    [{ name: "Rupees per connected order call", labels: ["Speech to text", "Text to speech", "Language model", "Telephony (assumed)"], values: [1.35, 2.25, 0.2, 1.38] }],
    {
      objectName: "Cost chart", x: 6.9, y: 1.5, w: 5.8, h: 4.3, barDir: "bar", chartColors: [HEX.accent1],
      showTitle: true, title: "Variable cost per connected order call (Rs)", titleFontSize: 15, titleColor: HEX.dk1, titleFontFace: "+mn-lt",
      showValue: true, dataLabelPosition: "outEnd", dataLabelFormatCode: "0.00", dataLabelFontSize: 13, dataLabelColor: HEX.dk1,
      dataLabelFontFace: "+mn-lt", showLegend: false, catAxisLabelColor: HEX.accent4, valAxisLabelColor: HEX.accent4,
      catAxisLabelFontSize: 13, catAxisLabelFontFace: "+mn-lt", valAxisHidden: true,
      valGridLine: { style: "none" }, catGridLine: { style: "none" }, catAxisOrientation: "maxMin",
    }
  );
  s.addText("About Rs 5.2 a connected call and Rs 17 an order at 30% conversion, against an estimated Rs 47-76 for a human telecaller", {
    objectName: "Cost takeaway", x: 6.9, y: 5.85, w: 5.8, h: 0.85, fontSize: 16, bold: true, color: C.accent2, valign: "top", isTextBox: true, margin: 0,
  });
  s.addNotes("Cost per connected order call: speech is vendor price times measured length (2.75 min, 1,125 characters of agent speech); the model figure is measured with caching (about Rs 0.20 at an assumed Rs 85 per dollar, a lower bound); telephony is an assumption of Rs 0.50 a minute pending a carrier quote. Cost per order = cost per call / conversion; 30% conversion is an assumption. Source: docs/deliverables/B-architecture-and-scale.md section 4, D-business-impact.md section 6. Human comparison (estimate): a telecaller completes about 80 conversations a day (D section 2, assumption) at an assumed fully loaded cost of Rs 25,000-40,000 a month (salary, seat, supervision, phone line; replace with Marico's figure), so Rs 1,140-1,820 a day, Rs 14-23 a connected call and Rs 47-76 an order at the same 30% conversion. The agent stays cheaper per order while at least 7-11% of connected calls end in an order. Rs 5.2 a call leaves out fixed costs (servers, the team, call review, compliance) and ringing time on unanswered calls.");

  const file = path.join(OUT, "scalability-approach.pptx");
  await pres.writeFile({ fileName: file });
  await applyTheme(file, THEME);
  return file;
}

(async () => {
  console.log(await solutionDeck());
  console.log(await scaleDeck());
})().catch((e) => { console.error(e); process.exit(1); });
