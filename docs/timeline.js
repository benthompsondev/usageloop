// One ordinary day in local minutes. Assume no other qualifying requests,
// an eligible first start and successful checks at the end of each buffer.
(() => {
  const windowMinutes = 300;
  const buffer = 1;
  const desk = 9 * 60;
  const reset = desk + windowMinutes;
  const first = document.querySelector("#start");
  const back = document.querySelector("#back");
  const [manual, scheduled] = document.querySelectorAll("#comparison .track");

  function clock(minutes) {
    const hour = Math.floor(minutes / 60);
    const part = minutes % 60;
    return (hour % 12 || 12) + (part ? ":" + String(part).padStart(2, "0") : "") +
      (hour < 12 ? "\u00a0AM" : "\u00a0PM");
  }

  function duration(minutes) {
    const hours = Math.floor(minutes / 60);
    const rest = minutes % 60;
    if (!hours) return rest + "m";
    return hours + "h" + (rest ? " " + rest + "m" : "");
  }

  function choices(select, from, to, initial) {
    for (let time = from; time <= to; time += 30) {
      select.add(new Option(clock(time), time, false, time === initial));
    }
    select.addEventListener("change", render);
  }

  function render() {
    const start = Number(first.value);
    const resume = Number(back.value);
    const second = start + windowMinutes + buffer;
    const third = second + windowMinutes + buffer;
    const end = Math.max(third, resume) + windowMinutes;
    for (const track of [manual, scheduled]) {
      track.style.setProperty("--hour", (100 * 60 / (end - start)) + "%");
    }
    const percent = minutes => (100 * minutes / (end - start)) + "%";

    function block(time, length = windowMinutes, gap = false) {
      const span = document.createElement("span");
      span.style.left = percent(time - start);
      span.style.width = percent(length);
      span.className = gap ? "gap" : "window";
      if (!gap) span.textContent = clock(time);
      return span;
    }

    manual.replaceChildren(block(desk), block(reset, resume - reset, true), block(resume));
    const running = resume >= third ? third : second;
    const windows = [start, second, third].map(time => {
      const segment = block(time);
      if (time === running) {
        segment.classList.add("active-at-return");
        segment.style.setProperty("--elapsed", (100 * (resume - time) / windowMinutes) + "%");
      }
      return segment;
    });
    scheduled.replaceChildren(...windows);
    document.querySelector("#manual").textContent =
      "Your 9 AM request starts the clock. After the 2 PM reset, it sits idle for " +
      duration(resume - reset) + " until you return at " + clock(resume) + ".";
    document.querySelector("#auto").textContent =
      "Automatic starts at " + clock(second) + " and " + clock(third) +
      ". At " + clock(resume) + ", you’re already " + duration(resume - running) + " into the window that started at " + clock(running) + ".";
    const remaining = document.createElement("strong");
    remaining.textContent = duration(running + windowMinutes - resume);
    document.querySelector("#result").replaceChildren(
      "Your next reset is ", remaining, " away instead of 5h."
    );
  }

  choices(first, 5 * 60, desk - 30, 6 * 60);
  choices(back, reset + 30, 17 * 60, 15 * 60);
  render();
  document.querySelector(".times").hidden = false;
})();
