import assert from "node:assert/strict";
import { exerciseLabelRules } from "./label-rules.browser.mjs";
import { createRequire } from "node:module";
import { createServer } from "vite";

const { chromium } = createRequire(import.meta.url)("playwright");
const entry = "virtual:google-review-browser-check";
const site = await createServer({
  server: { host: "127.0.0.1", port: 0 },
  plugins: [
    {
      name: "review-browser-fixture",
      resolveId(id) {
        if (id === entry) return "\0" + entry;
      },
      load(id) {
        if (id === "\0" + entry)
          return `
        import React from "react";
        import {createRoot} from "react-dom/client";
        import {Configuration} from "/web/Configuration.tsx";
        import "@dev-mainsequence/command-center-sdk/styles.css";
        createRoot(document.getElementById("root")).render(React.createElement(Configuration,{client:null}));
      `;
      },
      configureServer(server) {
        server.middlewares.use("/catalog-fixture", (_req, res) => {
          res.setHeader("Content-Type", "text/html");
          res.end("<!doctype html><title>Hosted catalog test</title>");
        });
        server.middlewares.use("/review-fixture", (_req, res) => {
          res.setHeader("Content-Type", "text/html");
          res.end(
            '<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1"><div id="root"></div><script type="module" src="/@id/' +
              entry +
              '"></script>',
          );
        });
      },
    },
  ],
});
await site.listen();
const browser = await chromium.launch({
  executablePath: process.env.ERP_TEST_CHROME || "/opt/google/chrome/chrome",
});
try {
  const catalogPage = await browser.newPage();
  await catalogPage.goto(site.resolvedUrls.local[0] + "catalog-fixture");
  const personal = await catalogPage.evaluate(async () => {
    const { personalModels } = await import("/web/MailCatalog.ts");
    let requested = "";
    const bridge = { sendPlatformRequest: async request => {
      requested = new URL(request.url).pathname + new URL(request.url).search;
      return Response.json({ providers: [{ provider: "test", enabled: true, default_model: "reader",
        models: [{ model: "reader", thinking_levels: ["low", "high"], default_thinking: "low" }],
        configured_credentials: [
          { uid: "ana-credential", user_uid: "ana", custom_id: "Ana", organization_environment_uid: "test-env", authenticated: true },
          { uid: "ben-credential", user_uid: "ben", custom_id: "Ben", organization_environment_uid: "test-env", authenticated: true },
        ],
      }] });
    }};
    const result = await personalModels(bridge, "test-env", "ana", "", new AbortController().signal);
    return { requested, items: result.items.map(item => [item.credential_uid, item.thinking_level, item.preferred]) };
  });
  assert.equal(personal.requested, "/api/v1/model-providers/?organization_environment_uid=test-env");
  assert.deepEqual(personal.items, [["ana-credential", "low", true], ["ana-credential", "high", false]]);
  await catalogPage.close();
  for (const mobile of [false, true]) {
    await exerciseLabelRules(browser, site.resolvedUrls.local[0] + "review-fixture", mobile);
    const context = await browser.newContext({
      viewport: { width: mobile ? 375 : 1280, height: 800 },
      hasTouch: mobile,
      isMobile: mobile,
    });
    const page = await context.newPage();
    page.setDefaultTimeout(6000);
    const uid = "2cd63474-a8f7-4020-af53-e66157a6fd53";
    const candidate = {
      external_id: "people:people/a",
      source: "contacts",
      first_name: "Robin",
      last_name: "Meyer",
      emails: ["robin@example.org"],
    };
    const row = {
      uid,
      kind: "contact",
      version: 1,
      status: "ready",
      subject: "Robin Meyer",
      source: { kind: "contact", contact_key: candidate.external_id },
      issues: [],
      matches: [],
      candidate,
    };
    let saved = 0;
    let setupRequired = false;
    let contactResponse = "results", signedIn = true, approved = false, importsEnabled = false;
    const profile = {uid, display_name:"Fixture provider / Invoice reader"};
    const profiles = [profile];
    let selectedModel = null;
    let previews = 0, starts = 0;
    const reads = [];
    const connection = { uid, status: "connected", display_email: "owner@example.org", generation: 1,
      granted_sources: ["contacts"], missing_permissions: ["gmail", "calendar_list", "calendar_events"] };
    await context.route("https://accounts.google.com/**", route => route.fulfill({contentType: "text/html", body: "<h1>Consent fixture</h1>"}));
    await page.route("**/api/connector/**", async (route) => {
      const req = route.request(),
        path = new URL(req.url()).pathname;
      if (/\/(sources|directory-contacts|mailbox|mail-import|record-import)\//.test(path)) reads.push(path);
      let json;
      if (path.endsWith("/configuration/"))
        json = setupRequired ? { bindings: [], setup_required: "Configure the Google OAuth client." } : { bindings: ["google-workspace.base.people-import", "crm.google-calendar", "crm.google-gmail", ...(importsEnabled ? ["google-workspace.finance.mail-import"] : [])], can_manage_mail_job: importsEnabled };
      else if (path.endsWith("/connections/"))
        json = {items: signedIn ? [connection] : []};
      else if (path.endsWith("/disconnect/")) {
        signedIn = false;
        json = {...connection, status: "disconnected", granted_sources: []};
      } else if (path.endsWith("/mail-import/job/")) {
        if (req.method() === "PUT") {
          assert.deepEqual(req.postDataJSON(), {expected_version:4, model_profile_uid:uid});
          selectedModel = profile;
        }
        json = {version:selectedModel ? 5 : 4, model_profile:selectedModel, daily_time_utc:"07:15"};
      } else if (path.endsWith("/mail-import/job/models/")) {
        assert.equal(req.method(), "GET");
        json = {items:profiles,more:false};
      } else if (path.endsWith("/mail-import/enrollment/")) {
        assert.equal(req.method(), "GET");
        json = {enabled:false, processor:selectedModel?.display_name ?? "", model_profile_uid:selectedModel?.uid ?? null,
          frequency:"off", daily_time_utc:"07:15", allow_pdf:false, requires_model_consent:false};
      }
      else if (path.endsWith("/oauth/start/")) {
        assert.equal(req.postDataJSON().binding, "google-workspace.account");
        starts++;
        json = {attempt_uid: uid, expires_in_seconds: 600, authorization_url: "https://accounts.google.com/fixture"};
      } else if (path.includes("/oauth/attempts/")) json = {status: approved ? "ready" : "waiting"};
      else if (path.endsWith("/oauth/complete/")) {
        assert.equal(req.postDataJSON().binding, "google-workspace.account");
        signedIn = true;
        connection.granted_sources = ["contacts", "calendar", "gmail"];
        connection.missing_permissions = [];
        json = connection;
      }
      else if (path.endsWith("/calendar.events/calendars/")) json = {items: [
        {id: "owner@example.org", summary: "Work calendar", primary: true}, {id: "another-id", summary: "Design team", primary: false}]};
      else if (path.endsWith("/calendar.events/preview/")) {
        const query = req.postDataJSON();
        assert.equal(Date.parse(query.time_max) - Date.parse(query.time_min), 30 * 86400000);
        json = {items:[{candidate:{external_id:"fixture-event",subject: query.calendar_id === "primary" ? "Morning meeting" : "Design review"},commit_claim_token:"event-claim"}]};
      } else if (path.endsWith("/mailbox/search/")) {
        const query = req.postDataJSON().query;
        assert.ok(["newer_than:30d", "project"].includes(query));
        json = {items:[{message_id:"id1",subject:query === "project" ? "Project update" : "Weekly update",from:"Test Sender",date:"2026-11-20"}]};
      } else if (path.endsWith("/mailbox/messages/id1/")) json = {fingerprint:"fixture-message",message:{body_text:"Message to review"}};
      else if (path.endsWith("/directory-contacts/add/")) {
        const item = req.postDataJSON();
        assert.deepEqual(item.candidate, candidate);
        assert.equal(item.claim, "fixture-review");
        if (mobile && !item.selected_uid) {
          json = {matches_revision:"fixture-revision",matches:[{uid,name:"Robin Meyer",email:"robin@example.org"}]};
        } else {
          if (mobile) assert.equal(item.selected_uid,uid);
          json = {uid, created: !mobile && saved === 0};
          saved++;
        }
      } else if (path.endsWith("/directory-contacts/preview/")) {
        assert.equal(req.postDataJSON().binding, "google-workspace.base.people-import");
        previews++;
        if (contactResponse === "failed") return route.fulfill({status: 502, json: {detail: "Google Contacts could not be read"}});
        const secondPage = req.postDataJSON().page_token === "page-two";
        const current = secondPage ? {...candidate, external_id: "people:people/b", first_name: "Sofia"} : candidate;
        json = {can_add_to_people:true, items: contactResponse === "empty" ? [] : [
          {candidate: current, commit_claim_token: "fixture-commit", claim_token: "fixture-review"}
        ], next_page_token: !secondPage && contactResponse === "pages" ? "page-two" : undefined};
      }
      else if (path.endsWith("/record-import/selections/")) {
        const item = req.postDataJSON();
        if (item.kind === "message") {
          assert.equal(item.fingerprint, "fixture-message");
          json = {...row, kind: "message", subject:"Project update", source:{message_id:"id1"}, fingerprint:item.fingerprint};
        } else if (item.kind === "event") {
          assert.equal(item.query.calendar_id, "another-id");
          assert.equal(item.claim, "event-claim");
          json = {...row, kind: "event", subject:"Design review", source:{}, candidate:{subject:"Design review"}};
        } else {
          throw Error("Contacts must not create a CRM selection");
        }
      }
      else if (/\/record-import\/(correspondent|message|event)\/$/.test(path)) json = {items: []};
      else if (path.endsWith("/options/")) json = {items: [], more: false};
 else throw Error("Unexpected connector route " + path);
      return route.fulfill({ json });
    });
    await page.goto(site.resolvedUrls.local[0] + "review-fixture");
    const tab = name => page.getByRole("tab", {name,exact:true});
    const contacts = () => tab("Contacts").click();
    await page.getByRole("heading", {name:"Account access"}).waitFor();
    assert.equal(await tab("Account").getAttribute("aria-selected"), "true");
    assert.deepEqual(reads, []);
    await contacts();
    const contact = page.getByRole("button", {name: "View Robin Meyer", exact: true});
    await contact.waitFor();
    assert.equal(previews, 1);
    assert.equal(starts, 0);
    assert.equal(await page.getByText(/CRM review/).count(),0);
    await contact.click();
    await page.getByRole("region", {name:"Contact details"}).getByText("robin@example.org").waitFor();
    assert.equal(saved,0);
    assert.ok(!reads.some(path => path.includes("/record-import/")));
    await tab("Account").click();
    await contacts();
    await page.getByRole("button",{name:"Back to contacts"}).click();
    await page.getByRole("button",{name:"Add Robin Meyer to People"}).click();
    if (mobile) {
      await page.getByRole("region",{name:"Matching people"}).waitFor();
      assert.equal(saved,0);
      await page.getByRole("button",{name:"Use Robin Meyer"}).click();
    }
    await page.getByText(mobile ? "Already in People." : "Added to People.", {exact:true}).waitFor();
    assert.equal(saved,1);
    if (mobile) await page.getByRole("button",{name:"Back to contacts"}).click();
    contactResponse = "pages";
    await page.getByRole("button", {name: "Refresh contacts"}).click();
    await page.getByRole("button", {name:"Load more contacts"}).waitFor();
    await page.getByRole("searchbox", {name:"Search contacts"}).fill("Sofia");
    await page.getByRole("button", {name: "View Sofia Meyer"}).waitFor();
    await page.getByRole("searchbox", {name:"Search contacts"}).fill("");
    assert.ok(await contact.isVisible());
    contactResponse = "failed";
    await page.reload();
    await contacts();
    await page.getByRole("alert").filter({hasText: "Google Contacts could not be read"}).waitFor();
    assert.equal(await page.getByText(/No saved contacts found/).count(), 0);
    contactResponse = "empty";
    await page.getByRole("button", {name: "Retry", exact: true}).click();
    await page.getByRole("status").filter({hasText: "No saved contacts found for owner@example.org"}).waitFor();
    signedIn = mobile;
    contactResponse = "results";
    await page.reload();
    const connect = page.getByRole("button", {name: mobile ? "Update Google access" : "Connect Google account", exact: true});
    await connect.waitFor();
    if (mobile) await page.evaluate(() => { window.open = () => null; });
    const popup = mobile ? null : page.waitForEvent("popup");
    await connect.click();
    if (popup) {
      const tab = await popup;
      await tab.getByRole("heading", {name: "Consent fixture"}).waitFor();
    } else {
      await page.getByRole("link", {name: "Authorize Google in a new tab"}).waitFor();
    }
    const readsBeforeApproval = reads.length;
    approved = true;
    await page.getByRole("heading", {name: "Account access"}).waitFor();
    await connect.waitFor({state:"hidden"});
    assert.equal(await tab("Account").getAttribute("aria-selected"), "true");
    assert.equal(reads.length, readsBeforeApproval);
    await page.reload();
    await page.getByRole("button", {name: "Disconnect account"}).click();
    await page.getByRole("button", {name: "Cancel",exact:true}).click();
    assert.equal(reads.length, readsBeforeApproval);
    assert.equal(await tab("Email imports").count(), 0);
    await tab("Calendar").click();
    await page.getByRole("button", {name:"Review Morning meeting"}).waitFor();
    await page.getByRole("button", {name:"Calendar", exact:true}).click();
    await page.getByRole("option", {name:"Design team"}).click();
    await page.getByRole("button", {name:"Review Design review"}).click();
    await page.getByRole("region", {name:"Design review"}).waitFor();
    await page.getByPlaceholder("Quarterly rollout review").fill("Draft meeting");
    await tab("Account").click();
    await tab("Calendar").click();
    assert.equal(await page.getByPlaceholder("Quarterly rollout review").inputValue(),"Draft meeting");
    assert.ok(!reads.some(path => path.includes("/mailbox/")));
    await tab("Gmail").click();
    await page.getByRole("button", {name:"Review Weekly update"}).waitFor();
    await page.getByRole("searchbox", {name:"Search messages"}).fill("project");
    await page.getByRole("button", {name:"Search",exact:true}).click();
    await page.getByRole("button", {name:"Review Project update"}).click();
    await page.getByText("Message to review", {exact:true}).waitFor();
    assert.equal(await page.getByRole("button",{name:"Publish email to shared CRM readers"}).isDisabled(),true);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.equal(starts, 1);
    assert.equal(saved, 1);
    assert.equal(
      await page.getByText("Setup guide", { exact: true }).count(),
      0,
    );
    importsEnabled = true;
    const beforeImports = reads.length;
    await page.reload();
    await page.getByRole("heading", {name:"Account access"}).waitFor();
    assert.equal(reads.length,beforeImports);
    await tab("Email imports").click();
    await page.getByRole("button", {name:"Manage Invoices"}).waitFor();
    assert.equal(reads.length,beforeImports);
    await page.getByRole("button", {name:"Import settings"}).click();
    await page.getByText("Daily imports start at 07:15 UTC.").waitFor();
    await page.getByRole("button", {name:"Back to email imports"}).click();
    await page.getByRole("button", {name:"Manage Invoices"}).click();
    await page.getByLabel("Mailbox stream", {exact:true}).click();
    await page.getByRole("option", {name:/Sent ·/}).click();
    const chooseModel = page.getByRole("button", {name:"Choose analysis model",exact:true});
    await chooseModel.waitFor();
    assert.equal(await page.getByRole("button", {name:"Enable Sent import"}).count(), 0);
    await chooseModel.click();
    const picker = page.getByLabel("Analysis model", {exact:true});
    await picker.waitFor();
    await page.getByRole("button", {name:"Back to Sent import"}).click();
    await chooseModel.click();
    const help = page.getByRole("button", {name:"Help for Analysis model"});
    if (mobile) await help.tap(); else await help.hover();
    await page.getByRole("tooltip").filter({hasText:"for this mailbox"}).waitFor();
    await page.keyboard.press("Escape");
    await picker.click();
    await page.getByRole("option", {name:profile.display_name}).click();
    await page.getByRole("button", {name:"Save analysis model"}).click();
    await page.getByRole("button", {name:"Enable Sent import"}).waitFor();
    await page.getByText(/Fixture provider .* will read subjects and selected message text from your sent mail/).waitFor();
    assert.equal(await chooseModel.count(), 0);
    await tab("Account").click();
    const disconnect = page.getByRole("button", {name:"Disconnect account"});
    await disconnect.click();
    await disconnect.click();
    await page.getByRole("button", {name:"Connect Google account"}).waitFor();
    assert.equal(await tab("Contacts").count(),0);
    setupRequired = true;
    await page.reload();
    await page.getByText("Configure the Google OAuth client.", { exact: true }).waitFor();
    assert.equal(await page.getByText("Setup guide", { exact: true }).count(), 0);
    await context.close();
  }
  console.log(
    "Verified desktop and mobile account-first loading, single consent, tab navigation, CRM reviews, import settings and disconnect.",
  );
} finally {
  await browser.close();
  await site.close();
}
