import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";

export async function exerciseLabelRules(browser, url, mobile) {
  const context = await browser.newContext({
    viewport: { width: mobile ? 375 : 1280, height: 850 }, hasTouch: mobile, isMobile: mobile,
  });
  const account = { uid: randomUUID(), generation: 1, display_email: "buyer@example.org",
    status: "connected", granted_sources: ["gmail"], missing_permissions: [] };
  const books = Object.fromEntries(["inbox", "sent"].map(s => [s, { revision: randomUUID(), rules: [] }]));
  let labels = [{ id: "label-original", display_name: "Alba billing" }, { id: "label-other", display_name: "Projects" }];
  let optionReads = 0;
  let processor = "";
  const calls = [];
  await context.route("**/api/connector/**", async route => {
    const req = route.request();
    const { pathname, searchParams } = new URL(req.url());
    const stream = searchParams.get("stream");
    const book = books[stream];
    let json, status = 200;
    calls.push(pathname);
    if (pathname.endsWith("/configuration/")) json = { bindings: ["google-workspace.finance.mail-import", "google-workspace.purchasing.mail-import"] };
    else if (pathname.endsWith("/connections/")) json = { items: [account] };
    else if (pathname.endsWith("/enrollment/")) json = { enabled: false, classes: [], frequency: "off", daily_time_utc: "07:15", processor, allow_pdf: false };
    else if (pathname.endsWith("/label-rules/options/")) {
      optionReads++;
      json = { labels, concepts: stream === "inbox" ? [{ class_key: "finance.vendor_bill", display_name: "Vendor bill", destination: "Finance" },
        { class_key: "purchasing.supplier_quotation", display_name: "Supplier quotation", destination: "Purchasing" }] :
        [{ class_key: "finance.customer_invoice", display_name: "Customer invoice", destination: "Finance" }],
        revision: book.revision, connection_uid: account.uid, generation: account.generation };
    } else if (pathname.endsWith("/label-rules/") && req.method() === "PUT") {
      const { expected_revision, rules } = req.postDataJSON();
      if (expected_revision === book.revision) json = books[stream] = { revision: randomUUID(), rules };
      else { status = 409; json = { detail: "Label rules changed. Reload to see the current rules." }; }
    } else if (pathname.endsWith("/label-rules/")) json = book;
    else if (pathname.endsWith("/reviews/") || pathname.endsWith("/activity/")) json = { items: [] };
    else throw new Error("Unexpected request in label settings: " + pathname);
    await route.fulfill({ status, json });
  });

  try {
    const prerequisites = await context.newPage();
    const callsBefore = calls.length;
    account.status = "disconnected";
    await prerequisites.goto(url);
    await prerequisites.getByRole("button", {name: "Connect Google account"}).waitFor();
    assert.equal(await prerequisites.getByRole("tab", {name: "Email imports"}).count(), 0);
    account.status = "connected";
    account.granted_sources = ["contacts"];
    account.missing_permissions = ["gmail"];
    await prerequisites.reload();
    await prerequisites.getByRole("tab", {name: "Email imports"}).click();
    await prerequisites.getByRole("button", {name: "View account access"}).click();
    await prerequisites.getByRole("button", {name: "Update Google access"}).waitFor();
    assert.equal(await prerequisites.getByRole("button", {name: "Manage label rules"}).count(), 0);
    assert.ok(!calls.slice(callsBefore).some(path => path.includes("/label-rules/")));
    await prerequisites.close();
    account.granted_sources = ["gmail"];
    account.missing_permissions = [];
    const open = async () => {
      const page = await context.newPage();
      page.setDefaultTimeout(7000);
      await page.goto(url);
      await page.getByRole("tab", {name: "Email imports"}).click();
      const toggle = page.getByRole("button", { name: "Label rules", exact: true });
      await toggle.waitFor();
      const readsBeforeOpen = optionReads;
      if (mobile) await toggle.tap(); else await toggle.press("Enter");
      await page.getByRole("button", { name: "Add rule" }).waitFor();
      assert.equal(optionReads, readsBeforeOpen + 1);
      return page;
    };
    const page = await open();
    const button = name => page.getByRole("button", { name, exact: true });
    assert.equal(optionReads, 1);
    await button("Add rule").click();
    const help = page.getByRole("button", { name: "Help for Gmail label", exact: true });
    if (mobile) await help.tap(); else await help.press("Enter");
    await page.getByRole("tooltip").filter({ hasText: "user-created label" }).waitFor();
    await page.keyboard.press("Escape");
    await page.getByLabel("Gmail label", { exact: true }).click();
    await page.locator("[data-resource-picker-popup] input").fill("alba");
    assert.equal(await page.getByRole("option", { name: "Projects" }).count(), 0);
    await page.getByRole("option", { name: "Alba billing" }).click();
    await page.getByLabel("ERP concepts", { exact: true }).click();
    await page.getByRole("option", { name: /Vendor bill/ }).click();
    await page.getByRole("option", { name: /Supplier quotation/ }).click();
    await page.keyboard.press("Escape");
    assert.match(await page.getByLabel("ERP concepts", { exact: true }).innerText(), /Vendor bill, Supplier quotation/);
    await button("Save rules").click();
    await page.getByText("Label rules saved.").waitFor();
    assert.deepEqual(books.inbox.rules, [{ label_id: "label-original", mode: "suggest", class_keys: ["finance.vendor_bill", "purchasing.supplier_quotation"] }]);
    const other = await open();
    await page.getByLabel("Action", { exact: true }).selectOption("direct");
    await page.getByText(/Matching messages can be opened/).waitFor();
    assert.equal(await button("Save rules").isDisabled(), true);
    await page.getByLabel("ERP concepts", { exact: true }).click();
    await page.getByRole("option", { name: /Vendor bill/ }).click();
    await button("Save rules").click();
    await page.getByText("Label rules saved.").waitFor();
    assert.equal(books.inbox.rules[0].mode, "direct");
    await other.getByRole("button", { name: "Remove rule" }).click();
    await other.getByRole("button", { name: "Save rules" }).click();
    await other.getByRole("alert").filter({ hasText: "Label rules changed" }).waitFor();
    assert.equal(await other.getByRole("group", { name: "Rule 1" }).count(), 0);
    await other.getByRole("button", { name: "Discard edits and reload" }).click();
    await other.getByText(/Matching messages can be opened/).waitFor();
    await other.close();
    await page.getByLabel("Mail stream", { exact: true }).selectOption("sent");
    await page.getByText(/Add a rule to use a Gmail label/).waitFor();
    labels[0].display_name = "Billing archive";
    await page.getByLabel("Mail stream", { exact: true }).selectOption("inbox");
    await page.getByText("Billing archive", { exact: true }).waitFor();
    labels = [{ id: "label-replacement", display_name: "Billing archive" }];
    await button("Reload rules").click();
    await page.getByText("Label unavailable", { exact: true }).waitFor();
    await button("Remove rule").click();
    await button("Save rules").click();
    await page.getByText("Label rules saved.").waitFor();
    assert.deepEqual(books.inbox.rules, []);
    assert.deepEqual(books.sent.rules, []);
    await button("Back to email imports").click();
    for (const [label, path] of [
      ["Invoices", "/docs/finance/invoices/"],
      ["Supplier bills", "/docs/finance/invoices/#supplier-bills"],
      ["Issued customer invoices", "/docs/finance/invoices/#issued-customer-invoices"],
      ["Purchase documents", "/docs/purchasing/orders/"],
      ["Supplier quotations", "/docs/purchasing/orders/#supplier-quotations"],
      ["Purchase orders", "/docs/purchasing/orders/#sent-purchase-orders"],
    ]) {
      const link = page.getByRole("link", { name: label + " (opens ERP guide in a new tab)", exact: true });
      const href = new URL(await link.getAttribute("href"));
      assert.equal(href.pathname + href.hash, path);
      assert.equal(await link.getAttribute("target"), "_blank");
    }
    assert.equal(await button("Import settings").count(), 0);
    await button("Manage Invoices").click();
    await page.getByText(/Choose your subscription in/).waitFor();
    assert.equal(await button("Choose analysis model").count(), 0);
    assert.equal(await button("Enable Inbox import").count(), 0);
    assert.ok(!calls.some(path => path.includes("/mail-import/job/")));
    processor = "Fixture";
    await button("Check again").click();
    await page.getByText("Daily at 07:15 UTC", {exact:true}).waitFor();
    await button("Enable Inbox import").waitFor();
    await page.getByLabel("Mailbox stream", {exact:true}).click();
    await page.getByRole("option", {name: /Sent ·/}).click();
    await button("Enable Sent import").waitFor();
    assert.ok(!calls.some(path => /messages|\/run\//.test(path)));
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  } finally {
    await context.close();
  }
}
