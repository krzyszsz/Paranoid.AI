import { test } from "node:test";
import assert from "node:assert/strict";
import { preview } from "./markdown.js";
import { transcript } from "./session.js";

test("chat, earlier answers and review summaries format without changing evidence", () => {
  const receipt = JSON.stringify({ phase: "FINAL", summary: "**Done**" });
  const [user, answer, log, summary, evidence] = transcript(
    "===== You =====\n    x = 1  \n===== Earlier assistant =====\n**ok**\n" +
      "===== Activity =====\n*raw*\n===== HARNESS EFFECTIVE REVIEW =====\n" + receipt,
  );
  assert.equal(user.body, "    x = 1  ");
  assert.match(preview(user.body), /<pre><code>x = 1  \n/);
  assert.ok(user.markdown && answer.markdown && summary.markdown);
  assert.match(preview(summary.body), /<strong>Done<\/strong>/);
  assert.equal(log.markdown, false);
  assert.ok(evidence.fold && !evidence.markdown);
  assert.equal(evidence.body, receipt);
});

test("raw HTML, unsafe links and image alt text cannot supply markup", () => {
  const html = preview(
    '<svg onload="alert(1)">\n![<img src=x>](https://example.org)\n' +
      "[x](javascript&#58;alert(1)) [x](data:text/html,evil) [x](/api/run)\n" +
      "~~~html\n</code><script>run()</script>\n~~~",
  );
  assert.doesNotMatch(html, /<(svg|img|a |script)/);
  assert.match(html, /&lt;script&gt;/);
  assert.match(html, /&lt;img src=x&gt;/);
});

test("unfinished fences stay legible and oversized messages fall back to source", () => {
  assert.match(preview("~~~py\nif a:\n    b()"), /if a:\n    b\(\)/);
  assert.equal(preview("x".repeat(256 * 1024 + 1)), null);
});

test("blank separators between Harness turns do not become activity", () => {
  const text = "===== END TURN =====\n\n\n===== Assistant =====\n    hello\n";
  assert.deepEqual(transcript(text).map((t) => t.body), ["    hello"]);
});
