export class LocalApi {
  constructor(key) {
    this.key = key;
  }
  async request(route, data) {
    let response;
    try {
      response = await fetch("/" + route, {
        headers: { "X-Session": this.key },
        method: data ? "POST" : "GET",
        body: data instanceof File ? data : JSON.stringify(data),
      });
    } catch {
      throw Error(
        "Cannot reach Paranoid.AI. Check Docker Compose. Reconnecting automatically.",
      );
    }
    const result = await response.json();
    if (!response.ok) throw Error(result.error || response.status);
    return result;
  }
  async upload(file, project) {
    const params = new URLSearchParams({
      file: project ? "image." + file.type.split("/")[1] : file.name,
    });
    if (project) params.set("project", project);
    return (await this.request("upload?" + params, file)).file;
  }
}

// Byte offsets belong to one session. A slow page must not append to a newly selected run.
export class Session {
  constructor(id = "") {
    this.id = id;
    this.offset = 0;
    this.text = "";
    this.more = false;
  }
  async read(api) {
    if (!this.id) return;
    do {
      const event = await api.request(
        "events?id=" + encodeURIComponent(this.id) + "&offset=" + this.offset,
      );
      this.offset += event.size;
      this.text += event.text;
      this.more = event.more && event.size > 0;
    } while (this.more);
  }
  export() {
    return JSON.stringify({ version: 1, text: this.text });
  }
}

export function transcript(text) {
  const parts = text.split(/(^===== .*? =====$)/gm);
  const turns = [];
  if (parts[0].trim())
    turns.push({ title: "Activity", body: parts[0], fold: false });
  for (let i = 1; i < parts.length; i += 2) {
    const title = parts[i].slice(6, -6),
      body = parts[i + 1].trim();
    if (title === "END TURN" || title === "Finished") {
      if (body) turns.push({ title: "Activity", body, fold: true });
      continue;
    }
    if (
      title === "VALIDATED FEEDBACK DECISION" ||
      title === "HARNESS EFFECTIVE REVIEW"
    ) {
      try {
        const record = JSON.parse(body.slice(body.indexOf("{")));
        if (record.phase && typeof record.summary === "string")
          turns.push({
            title:
              String(record.phase).replaceAll("_", " ") +
              " · " +
              (record.status || record.decision || ""),
            body: record.summary,
          });
      } catch {
        /* A receipt can span pages. Keep the raw text as well. */
      }
    }
    turns.push({
      title,
      body,
      fold: /reason|thinking|system|usage|context|REQUEST|RESPONSE|VALIDATED|EFFECTIVE|^USER$/i.test(
        title,
      ),
    });
  }
  return turns;
}

export function profile(settings) {
  return {
    memory: 48,
    top_k: 20,
    top_p: 0.95,
    retries: 1,
    critical: 0,
    layers: 999,
    repairs: 7,
    pushbacks: 3,
    compromises: 4,
    final_reviews: 1,
    ...settings,
  };
}
export const modelName = (file) =>
  file?.replace(/-00001-of-\d{5}/, "").replace(/\.gguf$/, "") || "";
export function chooseModel(profiles, current, file) {
  const selected = Object.entries(profiles).find(([, p]) => p.file === file);
  if (selected) return [selected[0], profile(selected[1])];
  return [
    "",
    {
      ...current,
      file,
      repo: "",
      folder: "",
      mtp: false,
      budget: 0,
      critical: 0,
    },
  ];
}
