(() => {
  "use strict";

  const byId = id => document.getElementById(id);
  const value = id => byId(id).value;
  const minute = 60000;
  const windowLength = 300 * minute;
  const dayLength = 1440 * minute;
  const localZone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  const zones = Intl.supportedValuesOf ? Intl.supportedValuesOf("timeZone") : [];
  for (const zone of new Set([localZone, "UTC", ...zones])) {
    byId("zone").add(new Option(zone.replaceAll("_", " "), zone));
  }

  // UTC numbers represent wall-clock fields only inside the conversion helpers.
  // Elapsed durations and comparisons always use real instants.
  function zoneClock(timeZone) {
    const format = new Intl.DateTimeFormat("en-CA", {
      timeZone, year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", hourCycle: "h23"
    });
    function wall(instant) {
      const fields = {};
      for (const item of format.formatToParts(instant)) fields[item.type] = +item.value;
      return Date.UTC(fields.year, fields.month - 1, fields.day, fields.hour, fields.minute);
    }
    const offset = instant => wall(instant) - instant;
    let repeated = false;
    function resolve(date, field, label) {
      const desired = date + byId(field).valueAsNumber;
      const offsets = new Set([offset(desired - dayLength), offset(desired), offset(desired + dayLength)]);
      const candidates = Array.from(offsets, delta => desired - delta)
        .filter(t => wall(t) === desired).sort((a, b) => a - b);
      if (!candidates.length) throw new Error(label + " falls in a clock change. Pick a time that exists in this zone.");
      if (candidates.length > 1) {
        repeated = true;
        return candidates[Number(value("fold"))];
      }
      return candidates[0];
    }
    function time(instant, base, showOffset = false) {
      const date = new Date(wall(instant));
      const day = Math.floor((date.getTime() - base) / dayLength);
      const h = date.getUTCHours();
      const m = String(date.getUTCMinutes()).padStart(2, "0");
      const suffix = day ? " (" + (day > 0 ? "+" : "") + day + "d)" : "";
      const delta = offset(instant) / minute;
      const zone = " UTC" + (delta < 0 ? "−" : "+") + Math.floor(Math.abs(delta) / 60)
        + ":" + String(Math.abs(delta) % 60).padStart(2, "0");
      return (h % 12 || 12) + ":" + m + (h < 12 ? " AM" : " PM") + suffix + (showOffset ? zone : "");
    }
    return {resolve, offset, time, repeated: () => repeated};
  }

  function sequence(first, end, wait, activeReset) {
    const windows = [];
    let start = first;
    while (start < end) {
      const reset = windows.length === 0 && activeReset ? activeReset : start + windowLength;
      windows.push({start, reset});
      start = reset + wait;
    }
    return windows;
  }

  function calculate() {
    const date = byId("date").valueAsNumber;
    const zone = zoneClock(value("zone"));
    const from = zone.resolve(date, "from", "Work start");
    if (value("from") === value("until")) throw new Error("Choose different start and end times for work.");
    const endDay = date + (value("until") < value("from") ? dayLength : 0);
    const until = zone.resolve(endDay, "until", "Work end");
    const anchor = zone.resolve(date + Number(value("day")) * dayLength, "anchor", value("anchor"));
    const active = value("mode") === "active";
    const target = value("mode") === "target";
    const reset = value("mode") === "start" ? anchor + windowLength : anchor;
    const first = active ? from : reset - windowLength;
    if (active && (reset <= from || reset > from + windowLength)) {
      throw new Error("For a window running when work begins, enter a reset after work starts and at most five elapsed hours later. Adjust the work start or day if needed.");
    }
    if (first >= until || first < from - dayLength) {
      throw new Error("Choose a first request before work ends and within 24 hours of the beginning of your shift. Check the day beside the time.");
    }
    const wait = Number(value("delay")) * minute;
    const rows = [
      {label: "On demand", windows: sequence(from, until, wait, active && reset)},
      {label: active ? "After this reset" : "Rolling starts", windows: sequence(first, until, minute, active && reset)}
    ];
    const left = Math.min(first, from);
    const right = Math.max(until, reset, rows[0].windows[0].reset);
    const clock = t => zone.time(t, date);
    const changed = zone.offset(left) !== zone.offset(Math.max(...rows.map(row => row.windows.at(-1).reset), right));
    const precise = t => zone.time(t, date, changed || zone.repeated());
    const answer = active ? "Reported reset at " + clock(reset)
      : target ? "Start at " + clock(first) : "First reset around " + clock(reset);
    const count = row => row.windows.filter(w => w.reset > from && w.reset < until).length;
    let insight;
    if (active) {
      insight = "Another request won’t move this reset. Both rows use the time you entered. Only the waits afterwards differ.";
    } else if (first === from) {
      insight = "Both clocks start together. Only the waits after each reset differ.";
    } else if (first > from) {
      insight = "This plan starts after work begins. It assumes you make no qualifying request before then.";
    } else if (reset <= from) {
      insight = "The first reset is at or before work starts. Check the later windows before spending allowance on an early request.";
    } else if (reset >= until) {
      insight = "Neither first reset happens before you finish. Starting early uses allowance without a reset during work.";
    } else {
      insight = "Starting at " + clock(first) + " instead of " + clock(from) + " could move your first reset from " + clock(from + windowLength) + " to " + clock(reset) + ". It won’t add quota.";
    }
    const counts = rows.map(count);
    if (!active && first < from && counts[0] === counts[1] && counts[1]) {
      insight += " Both schedules have the same number of resets during work.";
    }
    return {rows, left, right, from, until, first, reset, clock, precise, answer, insight, counts,
      active, repeated: zone.repeated(), changed};
  }

  function duration(ms) {
    const minutes = ms / minute;
    return [Math.floor(minutes / 60) && Math.floor(minutes / 60) + "h", minutes % 60 && minutes % 60 + "m"].filter(Boolean).join(" ");
  }

  function add(parent, tag, text, cls) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  function drawRow(plan, row, index) {
    const {left, right, from, until, clock, precise, active, counts} = plan;
    const percent = ms => (100 * ms / (right - left)) + "%";
    const container = add(byId("lanes"), "div", "", "row");
    const caption = add(container, "div", "", "caption");
    add(caption, "strong", row.label);
    add(caption, "span", counts[index] + " reset" + (counts[index] === 1 ? "" : "s") + " during work");
    const bar = add(container, "div", "", "bar");
    bar.setAttribute("aria-hidden", "true");
    const events = byId("events");
    add(events, "strong", row.label);
    const list = add(events, "ul", "");
    let last = left;
    const idle = end => {
      if (end > last) add(list, "li", "Idle for " + duration(end - last) + " · " + precise(last) + " to " + precise(end));
    };
    row.windows.forEach(({start, reset}, i) => {
      idle(start);
      const part = active && i === 0;
      const name = part ? "Active at work start" : "Start " + precise(start);
      add(list, "li", name + " · " + (part ? "reported reset " : "estimated reset ") + precise(reset));
      const bounded = Math.min(reset, right);
      const span = add(bar, "span", "");
      add(span, "b", part ? "Active" : "Start " + clock(start).split(" (")[0]);
      span.style.left = percent(start - left);
      span.style.width = percent(bounded - start);
      last = reset;
    });
    idle(until);
    for (const [a, b] of [[left, from], [until, right]]) {
      if (a >= b) continue;
      const shade = add(bar, "i", "");
      shade.style.left = percent(a - left);
      shade.style.width = percent(b - a);
    }
    const axis = add(container, "div", "", "axis");
    add(axis, "span", clock(left));
    add(axis, "span", clock(right));
    const resets = row.windows.filter(w => w.reset > from && w.reset < until);
    add(container, "div", resets.length
      ? "Resets during work · " + resets.map(w => precise(w.reset)).join("  /  ")
      : "No reset during work", "reset-list");
  }

  function fitLabels() {
    for (const label of document.querySelectorAll(".bar b")) {
      label.style.visibility = label.offsetWidth + 10 > label.parentElement.clientWidth ? "hidden" : "";
    }
  }

  function render() {
    const mode = value("mode");
    byId("when").textContent = {start: "First request", target: "Target reset", active: "Shown reset"}[mode];
    byId("active-hint").hidden = mode !== "active";
    byId("status").textContent = mode === "active" ? "Using your reported time" : "Illustrative schedule";
    byId("error").hidden = true;
    byId("export-error").textContent = "";
    byId("fold-choice").hidden = true;
    byId("output").hidden = true;
    let plan;
    try {
      if (!byId("controls").checkValidity()) throw new Error("Enter a valid work date (2000–2099) and all three times.");
      plan = calculate();
    } catch (error) {
      byId("error").hidden = false;
      byId("error").textContent = error.message;
      byId("compact").textContent = "Check the times below";
      return;
    }
    byId("fold-choice").hidden = !plan.repeated;
    byId("output").hidden = false;
    byId("answer").textContent = plan.answer;
    byId("compact").textContent = plan.answer;
    byId("insight").textContent = plan.insight;
    byId("lanes").replaceChildren();
    byId("events").replaceChildren();
    plan.rows.forEach((row, i) => drawRow(plan, row, i));
    fitLabels();
    byId("offsets").textContent = plan.changed || plan.repeated
      ? "Clock change nearby. Each full window lasts 300 elapsed minutes. Expand the times below for UTC offsets." : "";
  }

  // Draw only clock labels, never the date, zone, account data or form itself.
  function saveCard() {
    const plan = calculate();
    const canvas = document.createElement("canvas");
    canvas.width = 1200;
    canvas.height = 870;
    const ctx = canvas.getContext("2d");
    const mint = "#49e6bd";
    function label(text, x, y, size, color = "#edf3fa") {
      ctx.fillStyle = color;
      ctx.font = "600 " + size + "px system-ui, sans-serif";
      ctx.fillText(text, x, y, 1060);
    }
    ctx.fillStyle = "#101b29";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    label("USAGELOOP    /    CODEX    •    TIMING EXAMPLE", 70, 85, 32, mint);
    label(plan.answer, 70, 180, 62);
    label("Work   " + plan.clock(plan.from) + " to " + plan.clock(plan.until), 70, 245, 35);
    plan.rows.forEach((row, i) => {
      const y = 340 + 180 * i;
      const count = plan.counts[i];
      label(row.label + "   ·   " + count + (count === 1 ? " reset" : " resets") + " during work", 70, y, 36);
      const scale = 1060 / (plan.right - plan.left);
      ctx.fillStyle = "#304157";
      ctx.fillRect(70, y + 25, 1060, 48);
      ctx.fillStyle = i ? mint : "#94c9ff";
      for (const {start, reset} of row.windows) {
        ctx.fillRect(70 + (start - plan.left) * scale, y + 25, Math.max(1, (Math.min(plan.right, reset) - start) * scale - 3), 48);
      }
      const times = row.windows.filter(w => w.reset > plan.from && w.reset < plan.until)
        .map(w => plan.clock(w.reset));
      const start = plan.active ? "Active" : "Start " + plan.clock(row.windows[0].start);
      label(start + (times.length ? "    /    Reset " + times.join(" · ") : ""), 70, y + 118, 29);
    });
    label("Chart   " + plan.clock(plan.left) + " to " + plan.clock(plan.right)
      + (plan.changed || plan.repeated ? "   ·   Clock change included" : "   ·   Dark gaps are idle"), 70, 724, 30);
    label("Check actual limits in Settings → Usage. Starts use allowance.", 70, 778, 29);
    label("github.com/benthompsondev/usageloop", 70, 828, 30, mint);
    const link = document.createElement("a");
    link.download = "codex-window-example.png";
    link.href = canvas.toDataURL("image/png");
    link.click();
  }

  function example() {
    byId("controls").reset();
    byId("zone").value = localZone;
    const now = new Date();
    byId("date").valueAsNumber = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate());
    if (value("scenario") === "active") {
      byId("mode").value = "active";
      byId("anchor").value = "11:00";
    }
    if (value("scenario") === "short") byId("until").value = "10:00";
    byId("copy-status").textContent = shareHint;
    byId("copy-manually").hidden = true;
    render();
  }

  // Only fixed example IDs travel in the fragment. Ignore query strings and user inputs.
  const shareHint = byId("copy-status").textContent;
  const canonical = document.querySelector('link[rel="canonical"]').href;
  const scenario = byId("scenario");
  function readExample() {
    const id = location.hash.slice(1);
    if (!Array.from(scenario.options).some(option => option.value === id)) return;
    scenario.value = id;
    example();
  }
  scenario.addEventListener("change", () => {
    history.replaceState(null, "", "#" + scenario.value);
    example();
  });
  window.addEventListener("hashchange", readExample);
  byId("copy").addEventListener("click", async () => {
    const link = canonical + "#" + scenario.value;
    try {
      await navigator.clipboard.writeText(link);
      byId("copy-status").textContent = "Example link copied. Your edits weren’t included.";
      byId("copy-manually").hidden = true;
    } catch {
      const field = byId("copy-manually");
      field.value = link;
      field.hidden = false;
      field.select();
      byId("copy-status").textContent = "Copy the selected example link. It excludes your edits.";
    }
  });

  byId("controls").addEventListener("submit", event => event.preventDefault());
  byId("controls").addEventListener("input", event => {
    if (event.target.id === "mode") {
      byId("anchor").value = value("mode") === "start" ? "06:00" : "11:00";
      byId("day").value = "0";
    }
    if (event.target.id !== "fold") byId("fold").value = "0";
    render();
  });
  byId("example").addEventListener("click", example);
  byId("save").addEventListener("click", () => {
    try { saveCard(); } catch {
      byId("export-error").textContent = "Your browser couldn’t save this image. Try a screenshot of the comparison.";
    }
  });
  window.addEventListener("resize", fitLabels);
  byId("examples").hidden = false;
  byId("planner").hidden = false;
  example();
  readExample();
})();
