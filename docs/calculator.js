(() => {
  "use strict";

  const zh = document.documentElement.lang === "zh-CN";
  const say = (english, chinese) => zh ? chinese : english;
  const countLabel = n => zh ? "工作时段内重置 " + n + " 次" : n + " reset" + (n === 1 ? "" : "s") + " during work";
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
      if (!candidates.length) throw new Error(label + say(" falls in a clock change. Pick a time that exists in this zone.", "在这个时区因调时而不存在，请改选其他时间。"));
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
      const suffix = day ? " (" + (day > 0 ? "+" : "") + day + say("d)", "天)") : "";
      const delta = offset(instant) / minute;
      const zone = " UTC" + (delta < 0 ? "−" : "+") + Math.floor(Math.abs(delta) / 60)
        + ":" + String(Math.abs(delta) % 60).padStart(2, "0");
      const clock = zh ? String(h).padStart(2, "0") + ":" + m
        : (h % 12 || 12) + ":" + m + (h < 12 ? " AM" : " PM");
      return clock + suffix + (showOffset ? zone : "");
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
    const from = zone.resolve(date, "from", say("Work start", "上班时间"));
    if (value("from") === value("until")) throw new Error(say("Choose different start and end times for work.", "上班和下班时间不能相同。"));
    const endDay = date + (value("until") < value("from") ? dayLength : 0);
    const until = zone.resolve(endDay, "until", say("Work end", "下班时间"));
    const anchor = zone.resolve(date + Number(value("day")) * dayLength, "anchor", value("anchor"));
    const active = value("mode") === "active";
    const target = value("mode") === "target";
    const reset = value("mode") === "start" ? anchor + windowLength : anchor;
    const first = active ? from : reset - windowLength;
    if (active && (reset <= from || reset > from + windowLength)) {
      throw new Error(say("For a window running when work begins, enter a reset after work starts and at most five elapsed hours later. Adjust the work start or day if needed.", "上班时已经在计时的窗口，应在上班后五小时内重置。请核对上班时间和重置日期。"));
    }
    if (first >= until || first < from - dayLength) {
      throw new Error(say("Choose a first request before work ends and within 24 hours of the beginning of your shift. Check the day beside the time.", "首次请求必须早于下班时间，且不能比上班时间早超过 24 小时。请核对日期。"));
    }
    const wait = Number(value("delay")) * minute;
    const rows = [
      {label: say("On demand", "按需使用"), windows: sequence(from, until, wait, active && reset)},
      {label: active ? say("After this reset", "重置后自动接续") : say("Rolling starts", "自动接续"), windows: sequence(first, until, minute, active && reset)}
    ];
    const left = Math.min(first, from);
    const right = Math.max(until, reset, rows[0].windows[0].reset);
    const clock = t => zone.time(t, date);
    const changed = zone.offset(left) !== zone.offset(Math.max(...rows.map(row => row.windows.at(-1).reset), right));
    const precise = t => zone.time(t, date, changed || zone.repeated());
    const answer = active ? say("Reported reset at ", "账号显示的重置时间 ") + clock(reset)
      : target ? say("Start at ", "建议在此时启动 ") + clock(first) : say("First reset around ", "首次重置约在 ") + clock(reset);
    const count = row => row.windows.filter(w => w.reset > from && w.reset < until).length;
    let insight;
    if (active) {
      insight = say("Another request won’t move this reset. Both rows use the time you entered. Only the waits afterwards differ.", "再发请求也不会提前重置。两种安排都沿用你输入的重置时间，区别在于之后等多久才继续。");
    } else if (first === from) {
      insight = say("Both clocks start together. Only the waits after each reset differ.", "两种安排同时开始计时，只是重置后的等待时间不同。");
    } else if (first > from) {
      insight = say("This plan starts after work begins. It assumes you make no qualifying request before then.", "你选的启动时间晚于上班时间。此处假设在这之前没有发出符合条件的请求。");
    } else if (reset <= from) {
      insight = say("The first reset is at or before work starts. Check the later windows before spending allowance on an early request.", "上班时第一次重置已经完成或刚好发生。先看看后续窗口是否合适，再决定要不要提前消耗额度。");
    } else if (reset >= until) {
      insight = say("Neither first reset happens before you finish. Starting early uses allowance without a reset during work.", "两种安排都赶不上下班前重置。提前启动会消耗额度，这段工作时间内却用不上新的窗口。");
    } else {
      insight = zh
        ? "把首次请求从 " + clock(from) + " 提前到 " + clock(first) + "，首次重置就可能从 " + clock(from + windowLength) + " 提前到 " + clock(reset) + "。总额度不会增加。"
        : "Starting at " + clock(first) + " instead of " + clock(from) + " could move your first reset from " + clock(from + windowLength) + say(" to ", " 至 ") + clock(reset) + ". It won’t add quota.";
    }
    const counts = rows.map(count);
    if (!active && first < from && counts[0] === counts[1] && counts[1]) {
      insight += say(" Both schedules have the same number of resets during work.", " 两种安排在工作时段内的重置次数相同。");
    }
    return {rows, left, right, from, until, first, reset, clock, precise, answer, insight, counts,
      active, repeated: zone.repeated(), changed};
  }

  function duration(ms) {
    const minutes = ms / minute;
    return [Math.floor(minutes / 60) && Math.floor(minutes / 60) + say("h", " 小时"), minutes % 60 && minutes % 60 + say("m", " 分钟")].filter(Boolean).join(" ");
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
    add(caption, "span", countLabel(counts[index]));
    const bar = add(container, "div", "", "bar");
    bar.setAttribute("aria-hidden", "true");
    const events = byId("events");
    add(events, "strong", row.label);
    const list = add(events, "ul", "");
    let last = left;
    const idle = end => {
      if (end > last) add(list, "li", say("Idle for ", "空档 ") + duration(end - last) + " · " + precise(last) + say(" to ", " 至 ") + precise(end));
    };
    row.windows.forEach(({start, reset}, i) => {
      idle(start);
      const part = active && i === 0;
      const name = part ? say("Active at work start", "上班时已有窗口") : say("Start ", "启动 ") + precise(start);
      add(list, "li", name + " · " + (part ? say("reported reset ", "账号显示的重置时间 ") : say("estimated reset ", "预计重置 ")) + precise(reset));
      const bounded = Math.min(reset, right);
      const span = add(bar, "span", "");
      add(span, "b", part ? say("Active", "计时中") : say("Start ", "启动 ") + clock(start).split(" (")[0]);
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
      ? say("Resets during work · ", "工作时段内重置 · ") + resets.map(w => precise(w.reset)).join("  /  ")
      : say("No reset during work", "工作时段内没有重置"), "reset-list");
  }

  function fitLabels() {
    for (const label of document.querySelectorAll(".bar b")) {
      label.style.visibility = label.offsetWidth + 10 > label.parentElement.clientWidth ? "hidden" : "";
    }
  }

  function render() {
    const mode = value("mode");
    byId("when").textContent = {start: say("First request", "首次请求"), target: say("Target reset", "目标重置时间"), active: say("Shown reset", "显示的重置时间")}[mode];
    byId("active-hint").hidden = mode !== "active";
    byId("status").textContent = mode === "active" ? say("Using your reported time", "按你输入的重置时间计算") : say("Illustrative schedule", "时间示例");
    byId("error").hidden = true;
    byId("export-error").textContent = "";
    byId("fold-choice").hidden = true;
    byId("output").hidden = true;
    let plan;
    try {
      if (!byId("controls").checkValidity()) throw new Error(say("Enter a valid work date (2000–2099) and all three times.", "请选择有效的上班日期（2000 至 2099 年），并填好三个时间。"));
      plan = calculate();
    } catch (error) {
      byId("error").hidden = false;
      byId("error").textContent = error.message;
      byId("compact").textContent = say("Check the times below", "请检查下方时间");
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
      ? say("Clock change nearby. Each full window lasts 300 elapsed minutes. Expand the times below for UTC offsets.", "所选时段附近有时钟调整。每个完整窗口按实际经过的 300 分钟计算。展开下方明细可查看 UTC 时差。") : "";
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
    label(say("USAGELOOP    /    CODEX    •    TIMING EXAMPLE", "USAGELOOP    /    CODEX    •    时间示例"), 70, 85, 32, mint);
    label(plan.answer, 70, 180, 62);
    label(say("Work   ", "工作时段   ") + plan.clock(plan.from) + say(" to ", " 至 ") + plan.clock(plan.until), 70, 245, 35);
    plan.rows.forEach((row, i) => {
      const y = 340 + 180 * i;
      const count = plan.counts[i];
      label(row.label + "   ·   " + countLabel(count), 70, y, 36);
      const scale = 1060 / (plan.right - plan.left);
      ctx.fillStyle = "#304157";
      ctx.fillRect(70, y + 25, 1060, 48);
      ctx.fillStyle = i ? mint : "#94c9ff";
      for (const {start, reset} of row.windows) {
        ctx.fillRect(70 + (start - plan.left) * scale, y + 25, Math.max(1, (Math.min(plan.right, reset) - start) * scale - 3), 48);
      }
      const times = row.windows.filter(w => w.reset > plan.from && w.reset < plan.until)
        .map(w => plan.clock(w.reset));
      const start = plan.active ? say("Active", "计时中") : say("Start ", "启动 ") + plan.clock(row.windows[0].start);
      label(start + (times.length ? say("    /    Reset ", "    /    重置 ") + times.join(" · ") : ""), 70, y + 118, 29);
    });
    label(say("Chart   ", "时间轴   ") + plan.clock(plan.left) + say(" to ", " 至 ") + plan.clock(plan.right)
      + (plan.changed || plan.repeated ? say("   ·   Clock change included", "   ·   已计入时钟调整") : say("   ·   Dark gaps are idle", "   ·   深色间隔表示空档")), 70, 724, 30);
    label(say("Check actual limits in Settings → Usage. Starts use allowance.", "实际额度请在「设置 → 用量」中查看。启动会消耗额度。"), 70, 778, 29);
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
    const language = byId("language");
    if (language) language.hash = value("scenario");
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
      byId("copy-status").textContent = say("Example link copied. Your edits weren’t included.", "已复制示例链接，不含你修改的时间。");
      byId("copy-manually").hidden = true;
    } catch {
      const field = byId("copy-manually");
      field.value = link;
      field.hidden = false;
      field.select();
      byId("copy-status").textContent = say("Copy the selected example link. It excludes your edits.", "请复制选中的示例链接，其中不含你修改的时间。");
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
      byId("export-error").textContent = say("Your browser couldn’t save this image. Try a screenshot of the comparison.", "浏览器无法保存图片，请尝试截取对比结果。");
    }
  });
  window.addEventListener("resize", fitLabels);
  byId("examples").hidden = false;
  byId("planner").hidden = false;
  example();
  readExample();
})();
