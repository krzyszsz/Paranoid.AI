import {
  Activity,
  Timer,
  ArrowDownToLine,
  ArrowUpFromLine,
  Gauge,
  X,
  ChevronRight,
  MemoryStick,
  Cpu,
} from "lucide-preact";
import { useRef } from "preact/hooks";
import { modelName } from "./session.js";

const count = (value) =>
  Number.isFinite(value) ? value.toLocaleString("en-US") : "n/a";
const rate = (speed) =>
  Number.isFinite(speed) ? speed.toFixed(1) + " tok/s" : "n/a";
const gib = (bytes) =>
  Number.isFinite(bytes) ? (bytes / 2 ** 30).toFixed(1) + " GiB" : "n/a";
const ratio = (n, d) =>
  d > 0 && Number.isFinite(n) ? ((100 * n) / d).toFixed(1) + "%" : "n/a";
function time(seconds) {
  if (!Number.isFinite(seconds)) return "n/a";
  const s = Math.floor(seconds);
  return [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60]
    .map((n) => String(n).padStart(2, "0"))
    .join(":");
}

export function RunStats({ data: d, active }) {
  const dialog = useRef(null);
  const hw = d.machine || {};
  const live = active && d.live;
  const speed = live ? live.speed : d.last?.speed;
  const context = live
    ? live.context
    : d.last?.input == null
      ? null
      : d.last.input + (d.last.output || 0);
  const input =
    live?.processed != null ? (d.input || 0) + live.processed : d.input;
  const phase = live
    ? live.generated
      ? "Generating"
      : "Reading prompt"
    : active
      ? d.calls
        ? "Running"
        : "Starting"
      : "Run statistics";
  const fields = [
    ["Elapsed", time(d.elapsed)],
    ...(d.deadline_minutes
      ? [
          [
            "Time remaining",
            time(Math.max(0, d.deadline_minutes * 60 - d.elapsed)),
          ],
        ]
      : []),
    ["System RAM", gib(hw.ram_used) + " / " + gib(hw.ram_total)],
    ["GPU activity", ratio(hw.gpu, 100)],
    ["GPU memory", gib(hw.vram_used) + " / " + gib(hw.vram_total)],
    ["Completed calls", count(d.calls)],
    [live ? "Live decode" : "Last decode", rate(speed)],
    ["Mean decode", rate(d.mean_speed ?? (d.calls === 1 ? speed : null))],
    ["Input tokens", count(d.input)],
    ["Output tokens", count(d.output)],
    ["Cached input", count(d.cached)],
    ["Cache hit rate", ratio(d.cached, d.input)],
    [
      "Prompt processing",
      rate(d.prefill_ms > 0 ? (d.processed * 1000) / d.prefill_ms : null),
    ],
    ["Reasoning tokens", count(d.reasoning)],
    [
      "Prompt time",
      d.prefill_ms < 1000
        ? count(Math.round(d.prefill_ms)) + " ms"
        : time(d.prefill_ms / 1000),
    ],
    [
      "Generation time",
      d.decode_ms < 1000
        ? count(Math.round(d.decode_ms)) + " ms"
        : time(d.decode_ms / 1000),
    ],
  ];
  if (d.mtp || d.dflash || d.draft)
    fields.push(
      ["Draft accepted", count(d.accepted) + " / " + count(d.draft)],
      ["Acceptance rate", ratio(d.accepted, d.draft)],
    );
  return (
    <>
      <button
        id="stats"
        title="Run statistics"
        aria-label="Run statistics"
        onClick={() => dialog.current.showModal()}
      >
        <span class="throughput">
          <Activity /> {speed == null ? phase : rate(speed)}
        </span>
        <span class="metricIn" title="Input tokens, including live processing">
          <ArrowDownToLine />
          {count(input)}
        </span>
        <span class="metricOut" title="Total output tokens">
          <ArrowUpFromLine />
          {count(
            live?.generated != null
              ? (d.output ?? 0) + live.generated
              : d.output,
          )}
        </span>
        <span class="metricCtx" title="Current or last context">
          <Gauge />
          {ratio(context, d.context)}
        </span>
        <span class="machine" title="System RAM in use">
          <MemoryStick /> RAM {gib(hw.ram_used)}
        </span>
        <span class="machine" title="System GPU activity">
          <Cpu /> GPU {ratio(hw.gpu, 100)}
        </span>
        <span title="Elapsed">
          <Timer />
          {time(d.elapsed)}
        </span>
        <ChevronRight />
      </button>
      <dialog id="runDetails" ref={dialog} aria-labelledby="statsTitle">
        <form method="dialog">
          <button aria-label="Close">
            <X />
          </button>
        </form>
        <h2 id="statsTitle">
          <Activity /> {phase}
        </h2>
        <p class="statsModel">
          {modelName(d.model)} · {d.mode === "harness" ? "Harness" : "Direct"} ·{" "}
          {d.engine}
          {d.lazy ? " · SSD" : ""}
          {d.mtp ? " · MTP" : ""}
          {d.dflash ? " · DFlash2" : ""}
        </p>
        <div class="contextMeter">
          <span>{live ? "Current" : "Last"} context</span>
          <b>
            {count(context)} / {count(d.context)}
          </b>
          <meter
            min="0"
            max={d.context || 1}
            value={context || 0}
            aria-label="Context tokens"
          />
        </div>
        {live && (
          <p class="currentTokens">
            {count(live.generated)} generated · {count(live.processed)} prompt
            tokens processed
          </p>
        )}
        <dl>
          {fields.map(([label, value]) => (
            <div key={label}>
              <dt>{label}</dt>
              <dd>{value}</dd>
            </div>
          ))}
        </dl>
        <small>
          Totals cover completed calls. Live speed is sampled. Unreported values
          are marked n/a.
        </small>
      </dialog>
    </>
  );
}
