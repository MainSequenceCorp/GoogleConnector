// Run with the ERP modal browser test and an isolated, configured Google provider fixture.
import assert from "node:assert/strict";

export const ready = frame => frame.getByRole("region", { name: "Google Workspace connection", exact: true });
export const fixtureWrites = ["/api/connector/v1/oauth/start/"];

export async function exercise(frame, backend) {
  await frame.locator("body").evaluate(() => { window.open = () => null; });
  await frame.getByRole("button", {name: "Connect Google account", exact: true}).click();
  const link = frame.getByRole("link", {name: "Authorize Google in a new tab"});
  await link.waitFor();
  const authorization = new URL(await link.getAttribute("href"));
  assert.equal(authorization.origin, "https://accounts.google.com");
  const callback = new URL(authorization.searchParams.get("redirect_uri"));
  assert.equal(callback.origin, backend);
  assert.equal(callback.pathname, "/integrations/google-workspace/oauth/callback/");
  callback.searchParams.set("state", authorization.searchParams.get("state"));
  callback.searchParams.set("error", "access_denied");
  await fetch(callback, {redirect: "error"});
  await frame.getByRole("alert").filter({hasText: "Google authorization did not complete"}).waitFor();
}
