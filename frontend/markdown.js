import MarkdownIt from "markdown-it";

// Chat and imported archives are untrusted. Never interpret HTML or fetch media.
const md = new MarkdownIt({ html: false, breaks: true });
md.validateLink = (url) => /^https?:\/\//i.test(url);
const rules = md.renderer.rules;
rules.image = (tokens, i) => md.utils.escapeHtml(tokens[i].content);
rules.link_open = (tokens, i, options, env, renderer) => {
  tokens[i].attrSet("target", "_blank");
  tokens[i].attrSet("rel", "noopener noreferrer");
  return renderer.renderToken(tokens, i, options);
};
rules.table_open = () => '<div class="table-scroll"><table>\n';
rules.table_close = () => "</table></div>\n";
// The controller's CSP blocks inline styles, including Markdown table alignment.
for (const cell of ["th", "td"]) {
  rules[cell + "_open"] = (tokens, i) => {
    const align = tokens[i].attrGet("style");
    if (align === "text-align:right") return `<${cell} class="right">`;
    if (align === "text-align:center") return `<${cell} class="center">`;
    return `<${cell}>`;
  };
}

export function preview(body) {
  // A single pasted log can be almost as large as the entire archive limit.
  if (body.length > 256 * 1024) return null;
  try {
    return md.render(body);
  } catch {
    return null;
  }
}
