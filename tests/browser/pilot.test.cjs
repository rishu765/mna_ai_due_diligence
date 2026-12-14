const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");
const { after, before, test } = require("node:test");
const { chromium } = require("playwright");

const baseURL = process.env.MADD_BROWSER_BASE_URL;
const email = process.env.MADD_BOOTSTRAP_ADMIN_EMAIL;
const password = process.env.MADD_BOOTSTRAP_ADMIN_PASSWORD;
let browser;

before(async () => {
  assert.ok(baseURL && email && password, "Set the isolated CI target and bootstrap credentials");
  const target = new URL(baseURL);
  assert.equal(target.hostname, "127.0.0.1", "Run only against an isolated loopback server");
  const response = await fetch(new URL("/version", target), { redirect: "error" });
  assert.ok(response.ok, "The test server must be running");
  assert.equal((await response.json()).environment, "ci", "Use disposable CI data");
  browser = await chromium.launch({
    executablePath: process.env.MADD_BROWSER_EXECUTABLE || undefined,
  });
});

after(async () => {
  await browser?.close();
});

const heading = (page, name) => page.getByRole("heading", { name, exact: true });
const button = (page, name) => page.getByRole("button", { name, exact: true });
const nav = (page, name) => page.locator(`.nav-item[data-route="${name}"]`);

async function openNewDeal(t) {
  const context = await browser.newContext({ baseURL });
  t.after(() => context.close());
  context.setDefaultTimeout(10_000);
  context.setDefaultNavigationTimeout(10_000);
  const page = await context.newPage();
  await page.goto("/");
  await page.getByLabel("Work email").fill(email);
  await page.getByLabel("Password").fill(password);
  await button(page, "Sign in").click();
  await heading(page, "Your workspaces").waitFor();
  await page.reload();
  await heading(page, "Your workspaces").waitFor();

  const name = `Browser test ${randomUUID()}`;
  await button(page, "Create deal").click();
  await page.getByLabel("Deal name").fill(name);
  await page.getByLabel("Reporting currency").fill("USD");
  await button(page, "Create workspace").click();
  await page.locator("[data-deal-id]").filter({ hasText: name }).click();
  await page.waitForURL("**/#deal/*/overview");
  await nav(page, "overview").and(page.locator(".is-active")).waitFor();
  return page;
}

test("refresh and browser history preserve navigation until sign-out", { timeout: 60_000 }, async (t) => {
  const page = await openNewDeal(t);
  await page.getByText("Incident controls and audit trail", { exact: true }).click();
  const mode = page.getByLabel("Deal mode");
  await mode.selectOption("pause_ai");
  await page.getByLabel("Incident reference").fill("INC-100");
  await button(page, "Save incident mode").click();
  await page.getByText("Incident mode saved.", { exact: true }).waitFor();
  await page.getByText(/^deal_incident.updated/).waitFor();
  await mode.selectOption("normal");
  await page.getByLabel("Incident reference").fill("INC-100");
  await Promise.all([
    page.waitForResponse((response) => response.url().endsWith("/incident")
      && response.request().method() === "PUT" && response.ok()),
    button(page, "Save incident mode").click(),
  ]);
  await page.getByText("Workspace access, models and review policy", { exact: true }).click();
  await heading(page, "Deal members").waitFor();
  await page.getByLabel("Existing account email").waitFor();
  await heading(page, "Approved model builds").waitFor();
  await nav(page, "documents").click();
  await heading(page, "Virtual data room").waitFor();
  await nav(page, "findings").click();
  await heading(page, "Evidence-linked findings").waitFor();
  await page.reload();
  await heading(page, "Evidence-linked findings").waitFor();

  await page.goBack();
  await heading(page, "Virtual data room").waitFor();
  await page.goBack();
  await nav(page, "overview").and(page.locator(".is-active")).waitFor();
  await page.goBack();
  await heading(page, "Your workspaces").waitFor();
  await page.getByLabel("Search workspaces").fill("no-workspace-matches-this");
  await page.getByText("No workspaces match these filters.", { exact: true }).waitFor();
  assert.equal(await page.locator("[data-deal-id]:visible").count(), 0);
  await page.getByLabel("Search workspaces").clear();
  await page.getByLabel("Analysis status").selectOption("draft");
  assert.ok(await page.locator("[data-deal-id]:visible").count() > 0);
  await page.setViewportSize({ width: 390, height: 844 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goForward();
  await nav(page, "overview").and(page.locator(".is-active")).waitFor();
  await page.goForward();
  await heading(page, "Virtual data room").waitFor();
  await page.goForward();
  await heading(page, "Evidence-linked findings").waitFor();

  const newTab = await page.context().newPage();
  await newTab.goto("/");
  await heading(newTab, "Sign in to your deal workspace").waitFor();
  await newTab.close();

  const oldToken = await page.evaluate(() => sessionStorage.getItem("deallens.session"));
  assert.ok(oldToken);
  await button(page, "Sign out").click();
  await heading(page, "Sign in to your deal workspace").waitFor();
  assert.equal(await page.evaluate(() => sessionStorage.getItem("deallens.session")), null);
  await page.goBack();
  await heading(page, "Sign in to your deal workspace").waitFor();
  assert.equal(await heading(page, "Evidence-linked findings").isVisible(), false);
  await page.evaluate((token) => sessionStorage.setItem("deallens.session", token), oldToken);
  await page.reload();
  await heading(page, "Sign in to your deal workspace").waitFor();
  assert.equal(await page.evaluate(() => sessionStorage.getItem("deallens.session")), null);
});

test("a reviewer can preview and publish deal-specific rule versions", { timeout: 60_000 }, async (t) => {
  const page = await openNewDeal(t);
  await page.route("**/rules", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    const response = await route.fetch();
    const rules = await response.json();
    await route.fulfill({ response, json: { ...rules, can_suggest: true } });
  });
  await page.route("**/rules/suggest", async (route) => {
    const { rules } = route.request().postDataJSON();
    rules[0].conditions[0].threshold = "25";
    await route.fulfill({ json: { operation: "update", message: "Raise the threshold.", rules } });
  });
  await nav(page, "rules").click();
  await heading(page, "Deal rules").waitFor();
  await page.getByLabel("Describe a rule change").fill("Raise concentration threshold to 25%.");
  await button(page, "Suggest rule change").click();
  await page.getByText("Raise the threshold.", { exact: true }).waitFor();
  assert.equal(await page.getByLabel("Threshold").inputValue(), "20");
  await button(page, "Apply to draft").click();
  assert.equal(await page.getByLabel("Threshold").inputValue(), "25");
  await button(page, "Add rule").click();
  const card = page.locator("[data-rule-index]").last();
  await card.getByLabel("Rule name").fill("Adjusted EBITDA floor");
  await card.getByLabel("Metric").selectOption("adjusted_ebitda");
  await card.getByLabel("Comparison").selectOption("lt");
  await card.getByLabel("Threshold").fill("10");
  await button(page, "Preview changes").click();
  await heading(page, "Preview changes").waitFor();
  await page.getByText("Run analysis to preview outcomes against deal evidence.").waitFor();
  await button(page, "Publish rules").click();
  await page.getByText("Published version 1 · USD", { exact: true }).waitFor();
  await page.reload();
  await heading(page, "Adjusted EBITDA floor").waitFor();
  await page.locator("[data-rule-index]").last().getByLabel("Rule status").selectOption("false");
  await page.locator("[data-rule-index]").first().getByRole("button", { name: "Remove rule" }).click();
  await button(page, "Publish rules").click();
  await page.getByText("Published version 2 · USD", { exact: true }).waitFor();
  assert.equal(await page.locator("[data-rule-index]").count(), 1);
  assert.equal(await page.getByLabel("Rule status").inputValue(), "false");
});

test("uploaded evidence feeds analysis and explicit information exceptions release the report", { timeout: 60_000 }, async (t) => {
  const page = await openNewDeal(t);
  let preference = { mode: "auto", name: "" };
  await page.route("**/assistance", (route) => {
    if (route.request().method() === "PUT") preference = route.request().postDataJSON();
    return route.fulfill({ json: {
      configured: true,
      local: { ...preference, selected: "local:test", reason: "Qualified test model.",
        models: [{ name: "local:test" }] },
    } });
  });
  await page.route("**/questions/*/answer", (route) => route.fulfill({ json: {
    status: "answered",
    points: [{
      text: "The agreement requires consent before a change of control.",
      citations: [{
        source_id: "S1", filename: "spruce_customer_contract.txt", locator: "Section 7",
        quote: "Spruce Shops consent is required before a change of control.",
      }],
    }],
  } }));
  await nav(page, "documents").click();
  await heading(page, "No pilot documents uploaded").waitFor();
  await page.locator("#document-upload").setInputFiles([
    {
      name: "audited_financial_statements_FY2025.txt",
      mimeType: "text/plain",
      buffer: Buffer.from("Audited financial statements\nRevenue | FY2025 USD 80 million\nEBITDA | FY2025 USD 7.5 million"),
    },
    {
      name: "spruce_customer_contract.txt",
      mimeType: "text/plain",
      buffer: Buffer.from(
        "Customer agreement - Spruce Shops\n" +
        "Section 7 Change of control. Spruce Shops consent is required before a change of control.",
      ),
    },
  ]);
  await page.getByText("2 of 2 documents indexed.", { exact: true }).waitFor();

  await nav(page, "analysis").click();
  const modelSettings = page.locator("#local-model-settings");
  await modelSettings.getByLabel("Model").selectOption("manual|local:test");
  await modelSettings.getByRole("button", { name: "Save model preference" }).click();
  await modelSettings.getByRole("button", { name: "Save model preference" }).waitFor();
  await button(page, "Run analysis").click();
  await page.getByRole("alert").getByText("Add at least one diligence question.").waitFor();
  await page.getByLabel("Financial questions").fill("What is FY2025 EBITDA?");
  await page.getByLabel("Legal questions").fill("Does Spruce Shops require consent?\nWhat does Section 7 say?");
  await Promise.all([
    page.waitForResponse((response) => response.url().endsWith("/runs?source=uploaded")
      && response.request().method() === "POST" && response.status() === 201),
    button(page, "Run analysis").click(),
  ]);
  await heading(page, "Evidence by question").waitFor();
  await page.reload();
  await heading(page, "Evidence by question").waitFor();
  assert.equal(await modelSettings.getByLabel("Model").inputValue(), "manual|local:test");
  const legalQuestion = page.locator("#question-evidence details").filter({
    hasText: "Does Spruce Shops require consent?",
  });
  await legalQuestion.locator("summary").click();
  await legalQuestion.getByRole("button", { name: "Draft cited answer" }).click();
  await legalQuestion.getByRole("heading", { name: "Draft answer" }).waitFor();
  await legalQuestion.locator(".question-answer").getByText("Spruce Shops consent is required before a change of control.", { exact: true }).waitFor();
  await legalQuestion.getByText("spruce_customer_contract.txt", { exact: true }).first().waitFor();
  await page.locator("#question-evidence summary").filter({ hasText: "What does Section 7 say?" }).waitFor();
  await nav(page, "findings").click();
  const citedConsent = page.locator("details.finding").filter({
    has: page.locator("blockquote").filter({ hasText: "Spruce Shops consent is required" }),
  });
  await citedConsent.first().locator("summary").click();
  await citedConsent.first().getByText(/Spruce Shops consent is required/).waitFor();
  await nav(page, "overview").click();
  const workspaceSettings = page.getByText("Workspace access, models and review policy", { exact: true });
  await workspaceSettings.click();
  const reviewPolicy = page.locator("#deal-review-policy");
  assert.equal(await reviewPolicy.getByLabel("Review layout").inputValue(), "individual");
  const exceptions = reviewPolicy.getByLabel(/Allow reviewers to accept a release exception/);
  await exceptions.uncheck();
  const saveReviewPolicy = async () => {
    await Promise.all([
      page.waitForResponse((response) => response.url().endsWith("/review-policy")
        && response.request().method() === "PUT" && response.ok()),
      button(page, "Save review policy").click(),
    ]);
  };
  await saveReviewPolicy();
  await nav(page, "review").click();
  await heading(page, "Finding dispositions").waitFor();
  assert.ok(await page.locator("[data-finding-id]").count() > 0);
  assert.equal(await page.locator('option[value="accept_information_exception"]').count(), 0);
  await nav(page, "overview").click();
  await workspaceSettings.click();
  await reviewPolicy.getByLabel("Review layout").selectOption("demo_grouped");
  await exceptions.check();
  await saveReviewPolicy();
  await nav(page, "review").click();
  await heading(page, "Pending review decisions").waitFor();
  await nav(page, "report").click();
  await heading(page, "Report is not available").waitFor();
  await button(page, "Open review queue").click();

  const groups = page.locator("#grouped-review-form [data-review-group]");
  await heading(page, "Pending review decisions").waitFor();
  assert.equal(await groups.count(), 3);
  for (const group of await groups.all()) {
    await group.getByLabel("Decision").selectOption("approve_finding");
    await group.getByLabel("Reason").fill("Reviewed the synthetic evidence.");
  }
  const information = page.locator("[data-information-id]");
  assert.ok(await information.count() > 0);
  for (const item of await information.all()) {
    await item.getByLabel("Disposition").selectOption("accept_information_exception");
    await item.getByLabel("Reason").fill("Synthetic exercise. The reviewer owns the follow-up.");
  }
  await button(page, "Record pending decisions").click();
  const summary = page.locator(".report-section").filter({ has: heading(page, "Financial summary") });
  await summary.getByText("$7.5m", { exact: true }).waitFor();
  for (const [label, extension] of [
    ["Download PDF report", ".pdf"],
    ["Download Excel workbook", ".xlsx"],
  ]) {
    const [download] = await Promise.all([
      page.waitForEvent("download"),
      button(page, label).click(),
    ]);
    assert.ok(download.suggestedFilename().endsWith(extension));
    assert.equal(await download.failure(), null);
  }

  await nav(page, "analysis").click();
  const oldRun = await page.getByRole("heading", { name: /^Run [0-9a-f]{8}$/ }).textContent();
  assert.equal(await page.getByLabel("Financial questions").inputValue(), "What is FY2025 EBITDA?");
  await page.getByLabel("Financial questions").fill("What is FY2025 EBITDA?\nWhat revenue was reported in FY2025?");
  await page.getByLabel("Legal questions").fill("Does Spruce Shops require consent?");
  const rerunResponse = page.waitForResponse((response) =>
    response.url().includes("/runs?source=uploaded") && response.request().method() === "POST",
  );
  await button(page, "Run new analysis").click();
  const rerun = await (await rerunResponse).json();
  assert.ok(rerun.carried_approvals.length > 0);
  assert.ok(rerun.carried_approvals.every((approval) => approval.run_id === rerun.rerun.previous_run_id));
  await page.locator("#question-evidence summary").filter({
    hasText: "What revenue was reported in FY2025?",
  }).waitFor();
  assert.notEqual(await page.getByRole("heading", { name: /^Run [0-9a-f]{8}$/ }).textContent(), oldRun);
  assert.equal(await page.locator("#question-evidence summary").count(), 3);
  await heading(page, "What changed since the last run?").waitFor();
  await page.getByText("1 question searched · 2 reused · 1 removed", { exact: true }).waitFor();
  const [previousReport] = await Promise.all([
    page.waitForEvent("download"),
    button(page, "Download previous report").click(),
  ]);
  assert.equal(await previousReport.failure(), null);
});

test("a first run with zero actionable items still needs a named scope review", { timeout: 60_000 }, async (t) => {
  const page = await openNewDeal(t);
  await nav(page, "documents").click();
  await page.locator("#document-upload").setInputFiles({
    name: "public-company-profile.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("Public company profile\nThe chief executive officer is Ada Rivera."),
  });
  await page.getByText("1 of 1 documents indexed.", { exact: true }).waitFor();
  await nav(page, "analysis").click();
  await page.getByLabel("Operational questions").fill("Who is the chief executive officer?");
  await button(page, "Run analysis").click();
  await page.getByText("Analysis is ready for human review.", { exact: true }).waitFor();
  await nav(page, "report").click();
  await heading(page, "Report is not available").waitFor();
  await button(page, "Open review queue").click();
  await heading(page, "Review analysis scope").waitFor();
  await page.getByLabel("Overall review comment").fill("Reviewed the source coverage and limitations.");
  await button(page, "Record scope review").click();
  await button(page, "Download PDF report").waitFor();
  await button(page, "Download Excel workbook").waitFor();
});

test("the diligence tracker links received consent and an approved finding to a closing action", { timeout: 90_000 }, async (t) => {
  const page = await openNewDeal(t);
  const id = /#deal\/([^/]+)/.exec(page.url())[1];
  const token = await page.evaluate(() => sessionStorage.getItem("deallens.session"));
  const headers = { Authorization: `Bearer ${token}` };
  const root = `/pilot/deals/${id}`;
  async function call(method, endpoint, data, extra = {}) {
    const response = await page.request.fetch(endpoint, { method, data, headers: { ...headers, ...extra } });
    assert.ok(response.ok(), await response.text());
    return response.json();
  }
  const owner = await call("PUT", `${root}/memberships`, { email, role: "reviewer", can_export: true });
  const upload = (name, data) => call("POST", `${root}/documents`, data, {
    "X-Filename": name, "X-Upload-Batch": "tracker-browser", "Content-Type": "text/plain",
  });
  const run = () => call("POST", `${root}/runs?source=uploaded`, {
    questions: [{ workstream: "legal_contractual", text: "Does Apex Retail require consent under Section 7?" }],
  });
  await upload("apex_customer_contract.txt",
    "Customer Agreement - Apex Retail\nSection 7 Change of Control. Apex Retail consent is required before a change of control.");
  const first = await run();
  const item = first.review_information_items.find((request) => /consent/i.test(request.title));
  assert.ok(item);
  await page.reload();
  await nav(page, "tracker").click();
  await heading(page, "Diligence tracker").waitFor();
  await page.getByText("Add a request", { exact: true }).click();
  const create = page.locator('form[data-tracker-form="requests"]');
  await create.getByLabel("Request from latest run").selectOption(item.item_id);
  await create.getByLabel("Owner").selectOption(owner.user_id);
  await create.getByLabel("Due date").fill("2026-06-30");
  await button(page, "Add request").click();
  await heading(page, item.title).waitFor();
  await page.reload();
  await heading(page, item.title).waitFor();

  const consent = await upload("apex_signed_consent.txt",
    "Executed Apex Retail consent\nApex Retail hereby consents to Northstar Holdings acquiring SecureTech under Section 7.\nSigned by Apex Retail authorized signatory.");
  const second = await run();
  await call("POST", `${root}/runs/${second.run_id}/review`, {
    rationale: "Reviewed the Apex Retail agreement and signed consent.",
    decisions: [
      ...second.findings.map((finding) => ({ subject_type: "finding", subject_id: finding.finding_id,
        action: "approve_finding", rationale: "Verified the original clause." })),
      ...second.review_information_items.map((request) => ({
        subject_type: "missing_information", subject_id: request.item_id,
        action: "confirm_information_evidence", preferred_source_id: consent.document_id,
        rationale: "Verified the signed consent from Apex Retail.",
      })),
    ],
  });
  await page.reload();
  await heading(page, item.title).waitFor();
  await page.getByText("Update request", { exact: true }).click();
  const update = page.locator('form[data-tracker-form^="requests/"]');
  await update.getByLabel("Status").selectOption("resolved");
  await update.getByLabel("Evidence document").selectOption(consent.document_id);
  await update.getByLabel("Seller response or evidence received").fill("Received and verified signed Apex Retail consent.");
  await update.getByLabel("Reason for this update").fill("The reviewer confirmed the signed evidence.");
  await button(page, "Save request").click();
  await page.getByText("Reviewer confirmed the attached evidence.", { exact: true }).waitFor();
  await page.getByText("Add a deal impact", { exact: true }).click();
  const impact = page.locator('form[data-tracker-form="impacts"]');
  const finding = second.findings.find((value) => /consent/i.test(value.title));
  assert.ok(finding);
  await impact.getByLabel("Approved finding").selectOption(finding.finding_id);
  await impact.getByLabel("Owner").selectOption(owner.user_id);
  await impact.getByLabel("Impact type").selectOption("closing_action");
  await impact.getByLabel("Related request").selectOption({ label: item.title });
  await impact.getByLabel("Proposed action or decision").fill("Record Apex consent on the closing checklist.");
  await impact.getByLabel("Rationale").fill("The signed consent addresses the Section 7 requirement.");
  await button(page, "Add deal impact").click();
  await page.getByRole("paragraph").filter({ hasText: "Record Apex consent on the closing checklist." }).waitFor();
  await page.getByText("Reviewed finding and citations", { exact: true }).click();
  await page.locator("[data-tracker-finding] details.finding").waitFor();
  await page.getByText("Update impact", { exact: true }).click();
  const editImpact = page.locator('form[data-tracker-form^="impacts/"]');
  await editImpact.getByLabel("Status").selectOption("decided");
  await Promise.all([
    page.waitForResponse((response) => response.url().includes("/tracker/impacts/")
      && response.request().method() === "PUT" && response.ok()),
    button(page, "Save deal impact").click(),
  ]);
  await nav(page, "brief").click();
  await heading(page, "Deal decision brief").waitFor();
  await heading(page, "Material findings").waitFor();
  await heading(page, "Agreed actions").waitFor();
  await page.getByText(/New source · apex_signed_consent.txt/).waitFor();
  await page.getByText(/Record Apex consent on the closing checklist./).waitFor();
  await page.getByText("No outstanding requests.", { exact: true }).waitFor();
});
