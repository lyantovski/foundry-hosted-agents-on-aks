// Copyright (c) Microsoft Corporation. Licensed under the MIT License.
//
// Mixes the narration into the recorded walkthrough and writes
// 02-travel-multi-agent/media/demo-walkthrough.mp4 (H.264 video, AAC audio). Requires ffmpeg.
//
// Inputs in .narration/ (see README):
//   walkthrough.webm  silent recording from record-walkthrough.js
//   cues.json         [{ id, offsetMs, holdMs }] caption times in the recording,
//                     optionally { "cues": [...], "cuts": [[startMs, endMs], ...] }
//   <id>.wav          narration clips from synthesize-narration.ps1
//
// When a narration clip is longer than its caption was on screen, the frame is
// frozen at the end of the caption so the speech never overlaps the next step.
// Cuts remove dead time from the recording.
// Usage: node build-video.js [work-dir] [output.mp4]
//   work-dir defaults to .narration and must contain recording.webm (or
//   walkthrough.webm), cues.json and the narration WAV files.

"use strict";

const fs = require("fs");
const path = require("path");
const { execFileSync } = require("child_process");

const WORK = path.resolve(process.argv[2] || path.join(__dirname, ".narration"));
const INPUT = ["recording.webm", "walkthrough.webm"].map((f) => path.join(WORK, f)).find((f) => fs.existsSync(f));
const CUES = path.join(WORK, "cues.json");
const OUTPUT = path.resolve(process.argv[3] || path.join(__dirname, "..", "demo-walkthrough.mp4"));
if (!INPUT || !fs.existsSync(CUES)) throw new Error(`${WORK} needs recording.webm and cues.json. Record first.`);
const SPEECH_LEAD_MS = 250;
const SPEECH_TAIL_MS = 600;

function wavDurationMs(file) {
  const buf = fs.readFileSync(file);
  const byteRate = buf.readUInt32LE(28);
  let offset = 12;
  while (offset < buf.length - 8) {
    const id = buf.toString("ascii", offset, offset + 4);
    const size = buf.readUInt32LE(offset + 4);
    if (id === "data") return Math.round((size / byteRate) * 1000);
    offset += 8 + size;
  }
  throw new Error(`No audio data in ${file}`);
}

function probeDurationMs(file) {
  const out = execFileSync("ffprobe", ["-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", file]);
  return Math.round(parseFloat(out.toString()) * 1000);
}

const raw = JSON.parse(fs.readFileSync(CUES, "utf8").replace(/^\uFEFF/, ""));
const cues = (Array.isArray(raw) ? raw : raw.cues).slice().sort((a, b) => a.offsetMs - b.offsetMs);
const cuts = (Array.isArray(raw) ? [] : raw.cuts || []).slice().sort((a, b) => a[0] - b[0]);
const totalMs = probeDurationMs(INPUT);

// Timeline edits: freezes (insert held frames) and cuts, in source time.
const clips = [];
const freezes = [];
for (const cue of cues) {
  const wav = path.join(WORK, `${cue.id}.wav`);
  if (!fs.existsSync(wav)) { console.warn(`No narration for '${cue.id}'; skipping.`); continue; }
  const speechMs = wavDurationMs(wav);
  clips.push({ ...cue, wav, speechMs });
  const needed = SPEECH_LEAD_MS + speechMs + SPEECH_TAIL_MS;
  const hold = cue.holdMs ?? needed;
  if (needed > hold) freezes.push({ atMs: Math.min(cue.offsetMs + hold - 700, totalMs - 40), durMs: needed - hold });
}

// Maps a source time to the output time after freezes and cuts.
function mapTime(t) {
  let out = t;
  for (const f of freezes) if (f.atMs <= t) out += f.durMs;
  for (const [s, e] of cuts) if (e <= t) out -= e - s; else if (s < t) out -= t - s;
  return out;
}

// Build the video segments: keep [start, end) ranges between cuts, splitting at freeze points.
const keep = [];
let cursor = 0;
for (const [s, e] of cuts) { if (s > cursor) keep.push([cursor, s]); cursor = Math.max(cursor, e); }
if (cursor < totalMs) keep.push([cursor, totalMs]);

const segments = [];
for (const [s, e] of keep) {
  let start = s;
  for (const f of freezes.filter((x) => x.atMs >= s && x.atMs < e)) {
    segments.push({ start, end: f.atMs, freezeMs: f.durMs });
    start = f.atMs;
  }
  segments.push({ start, end: e, freezeMs: 0 });
}

const filters = [];
segments.forEach((seg, i) => {
  let chain = `[0:v]trim=start=${seg.start / 1000}:end=${seg.end / 1000},setpts=PTS-STARTPTS`;
  if (seg.freezeMs) chain += `,tpad=stop_mode=clone:stop_duration=${seg.freezeMs / 1000}`;
  filters.push(`${chain}[v${i}]`);
});
filters.push(`${segments.map((_, i) => `[v${i}]`).join("")}concat=n=${segments.length}:v=1:a=0,fps=25,format=yuv420p[vout]`);

const inputs = ["-i", INPUT];
clips.forEach((clip, i) => {
  inputs.push("-i", clip.wav);
  const delay = Math.max(0, mapTime(clip.offsetMs) + SPEECH_LEAD_MS);
  filters.push(`[${i + 1}:a]aresample=48000,adelay=${delay}|${delay}[a${i}]`);
});
filters.push(`${clips.map((_, i) => `[a${i}]`).join("")}amix=inputs=${clips.length}:normalize=0:dropout_transition=0,loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000,apad[aout]`);

const filterFile = path.join(WORK, "filter.txt");
fs.writeFileSync(filterFile, filters.join(";\n"));
execFileSync("ffmpeg", [
  "-y", "-hide_banner", "-loglevel", "error", ...inputs,
  "-/filter_complex", filterFile,
  "-map", "[vout]", "-map", "[aout]", "-shortest",
  "-c:v", "libx264", "-preset", "medium", "-crf", "23",
  "-c:a", "aac", "-b:a", "128k", "-ac", "2", "-movflags", "+faststart", OUTPUT,
], { stdio: "inherit" });

const added = freezes.reduce((n, f) => n + f.durMs, 0);
const removed = cuts.reduce((n, [s, e]) => n + (e - s), 0);
console.log(`Wrote ${OUTPUT}`);
console.log(`  ${clips.length} narration clips, ${freezes.length} freezes (+${(added / 1000).toFixed(1)}s), cuts -${(removed / 1000).toFixed(1)}s`);
console.log(`  duration ${(probeDurationMs(OUTPUT) / 1000).toFixed(1)}s, ${(fs.statSync(OUTPUT).size / 1048576).toFixed(1)} MB`);
