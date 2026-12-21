// Playback is local. Only meetings and utterances received from the service
// are shown. Navigating the transcript never starts, stops or alters a meeting.
window.MeetingStage = function MeetingStage(callbacks) {
  "use strict";
  const {onSources, onReport, onCancel, onInterject} = callbacks;
  const $ = id => document.getElementById(id);
  const reduce = matchMedia("(prefers-reduced-motion: reduce)");
  const art = window.createOfficeArt();
  const escapeText = s => String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[c]);
  const shape = {
    chat:'M5 4h14q2 0 2 2v9q0 2-2 2H9l-5 4v-4q-2 0-2-2V6q0-2 3-2ZM7 10h.1m4.7 0h.1m4.7 0h.1',
    report:'M6 3h9l4 4v14H5V3ZM14 3v5h5M8 12h8m-8 4h6',
    stack:'M3 7l9-4 9 4-9 4zM3 12l9 4 9-4M3 17l9 4 9-4',
    redo:'M4 10a8 8 0 1 1 1 7M4 4v6h6', back:'M10 5l-7 7 7 7M4 12h16',
    print:'M6 8V3h12v5m-12 9H3V8h18v9h-3m-12-3h12v7H6ZM17 11h1',
    download:'M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5',
    play:'M7 4l12 8-12 8Z',pause:'M8 5v14M16 5v14',prev:'M5 5v14M19 5 9 12l10 7Z',
    next:'M19 5v14M5 5l10 7-10 7Z',check:'M5 13l4 4L20 6',
    hand:'M6 14V6a1.5 1.5 0 1 1 3 0v5-7a1.5 1.5 0 1 1 3 0v7-8a1.5 1.5 0 1 1 3 0v8-6a1.5 1.5 0 1 1 3 0v8l1-2a1.6 1.6 0 0 1 3 1l-3 6c-2 4-9 5-13 0l-4-6a1.6 1.6 0 0 1 2-2Z',
    log:'M8 5h13M8 12h13M8 19h13M3 5h.1M3 12h.1M3 19h.1',
    pin:'m15 3 6 6-4 1-4 5v4l-8-8h4l5-4zM9 15l-6 6',
    info:'M12 3a9 9 0 1 1-.01 0M12 11v5m0-9v.2',
    close:'m6 6 12 12M6 18 18 6',arrow:'m9 5 7 7-7 7',
    wave:'M3 10v4m4-7v10m5-14v18m5-14v10m4-7v4',
    link:'M9 15l6-6M8 9l-3 3a5 5 0 0 0 7 7l3-3M16 15l3-3a5 5 0 1 0-7-7L9 8',
    warn:'M12 3 2 20h20ZM12 9v4m0 3v.1',up:'M4 17 17 4M6 4h11v11',
    motion:'M8 3v5l5 1-5 2v5l-2-5-5-2 5-1zM18 10l1 4 4 1-4 2-1 4-2-4-4-2 4-1z',
    user:'M16 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM4 21v-2q0-5 8-5t8 5v2'
  };
  const icon = k => '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="' + (shape[k] || "") + '"/></svg>';
  const phases = ["会前准备", "独立分析", "交叉讨论", "汇总结论"];
  const team = OfficeTeam.create(() => localStorage);
  const people = OfficeTeam.pets.map((p, i) =>
    [p.name, p.job + (i === 4 ? " · 主持人" : ""), p.short, p.color]);
  people.push(["你", "会议参与者", "你", "#e2dfec"]);
  const categories = {
    done:"已完成", running:"运行中", queued:"排队中", waiting:"待处理", blocked:"阻塞", other:"待核实"
  };
  let meeting = null, turns = [], facts = new Map(), lastUpdate = "";
  let cursor = 0, playing = false, speed = 1, active = false, followLive = true;
  let timer = 0, toastTimer = 0, drawing = 0, canvasTime = 0, lastTick = performance.now();
  let roles, look, paint, still = reduce.matches, modalFrom;
  const current = () => turns[cursor];
  const running = () => meeting?.status === "running";
  const atEnd = () => cursor >= turns.length - 1;
  const visible = () => active && !$("meeting").hidden && !document.hidden && !$("modal").open;
  const position = () => cursor;
  const role = t => Number.isInteger(t?.who) && people[t.who] ? t.who : 4;
  const name = t => people[role(t)][0];
  const number = n => String(n).padStart(2,"0");
  const atLatest = () => Math.max(0, turns.length - 1);

  document.querySelectorAll("[data-icon]").forEach(el =>
    el.insertAdjacentHTML("afterbegin", icon(el.dataset.icon)));
  art.icon($("logo"), "logo", {});

  // Match the main office's stable scenery and locally owned outfit for the same team.
  function project(id, label) {
    id = String(id || "");
    $("projectName").textContent = label || id;
    $("projectName").title = label || id;
    const theme = /pawdoku/i.test(id + label) ? 0 : /jam[ _-]*bus/i.test(id + label) ? 1 : 2;
    const variant = theme === 2 && id ? Array.from(id).reduce(
      (h, ch) => (Math.imul(h, 31) + ch.codePointAt(0)) >>> 0, 7) : 0;
    paint = {project:variant ? variant % 3 : theme, variant};
    art.icon($("bus"), theme === 2 && id ? "folder" : ["paw","bus","fox"][theme], {});
  }
  function wardrobe() {
    team.sync();
    const stats = team.stats();
    roles = OfficeTeam.pets.map((p, i) => ({kind:"idle", accessory:stats.gear[i]}));
    let prefs;
    try { prefs = JSON.parse(localStorage.getItem("devconductor.office.look.v1")); }
    catch { /* Storage may be unavailable in a private window. */ }
    look = {night:!!prefs?.night, decor:stats.decor};
    still = reduce.matches || !!prefs?.paused;
  }
  wardrobe();
  project("", "");

  function progress(counts = {}) {
    const n = key => Number.isSafeInteger(counts?.[key]) && counts[key] >= 0 ? counts[key] : 0;
    const total = n("total");
    let offset = 0, bars = "", legend = "";
    for (const [key, label] of Object.entries(categories)) {
      const size = n(key);
      if (size) bars += '<rect class="' + key + '" x="' + offset + '" width="' + size + '" height="1"/>';
      offset += size;
      legend += '<span><i class="' + key + '"></i>' + label + '<b>' + size + '</b></span>';
    }
    return '<div class="row"><h3>版本进度</h3><span>已完成 ' + n("done") + ' / ' + total + ' 项</span></div>' +
      '<svg class="meter" viewBox="0 0 ' + Math.max(1, total) + ' 1" preserveAspectRatio="none" aria-hidden="true">' +
      bars + '</svg><div class="legend">' + legend + '</div>';
  }
  function person(id) {
    return '<div class="avatar">' + (id === 5 ? icon("user") :
      '<canvas data-pet="' + id + '" aria-hidden="true"></canvas>') + '</div>';
  }
  function faces(el) {
    for (const c of el.querySelectorAll("canvas[data-pet]")) {
      const i = Number(c.dataset.pet);
      c.parentElement.style.backgroundColor = people[i][3];
      art.portrait(c, i, {time:0, roles, reduced:true});
    }
  }
  function reference(id) {
    const item = facts.get(id);
    const text = escapeText(item?.title ? id + " · " + item.title : id);
    return '<button class="ref" data-file="' + escapeText(id) + '" title="' + text + '">' +
      icon("link") + '<span>' + text + '</span></button>';
  }
  function turnHTML(t, i, full = false) {
    const who = role(t);
    const answer = t.question ? '<div class="say">' + person(5) +
      '<div class="entry"><div class="meta"><strong>你</strong>现场插话</div><p>' +
      escapeText(t.question) + '</p></div></div>' : "";
    const refs = Array.from(new Set(t.refs || []), reference).join("");
    const replay = full ? '<button class="textbtn" data-jump="' + escapeText(i) + '">回看这条发言' +
      icon("play") + '</button>' : "";
    return answer + '<div class="say' + (i === cursor ? " now" : "") + '">' + person(who) +
      '<div class="entry"><div class="meta"><strong>' + name(t) + '</strong>' + people[who][1] +
      (i === cursor ? icon("wave") : "") + '<small>#' + number(i + 1) + '</small></div><p>' +
      escapeText(t.body) + '</p>' + refs + replay + '</div></div>';
  }

  const seats = OfficeTeam.pets.map((pet, i) => {
    const b = document.createElement("button");
    b.className = "seat";
    b.innerHTML = pet.name + "<span>" + pet.short + "</span>";
    b.title = "查看" + pet.name + "的发言";
    b.setAttribute("aria-label", b.title);
    b.onclick = () => log(i);
    $("seats").append(b);
    return b;
  });
  const phaseButtons = phases.map((phase, i) => {
    if (i) $("phaseNav").append(document.createElement("i"));
    const b = document.createElement("button");
    // Revisions retain earlier conclusions. The last phase goes to the newest one.
    b.onclick = () => go(i === 3 ? turns.map(t => t.phase).lastIndexOf(i) :
      turns.findIndex(t => t.phase === i));
    b.innerHTML = '<span class="step"></span>' + phase;
    $("phaseNav").append(b);
    return b;
  });
  function positionSpeech() {
    const scene = $("scene").getBoundingClientRect();
    if (!scene.width) return;
    const canvas = $("room").getBoundingClientRect();
    const x = i => canvas.left - scene.left + art.seats[i] * canvas.width / art.W;
    seats.forEach((s,i) => {s.style.left = x(i) + "px"});
    const bubble = $("speech");
    const anchor = x(current() ? role(current()) : 2);
    const half = bubble.offsetWidth / 2;
    const cap = scene.width - half - $("animation").offsetWidth - 18;
    const left = Math.max(half + 7, Math.min(cap, anchor));
    bubble.style.left = left + "px";
    bubble.style.setProperty("--tip", Math.min(2 * half - 10, Math.max(10, half + anchor - left)) + "px");
  }
  function animate() {
    clearTimeout(drawing);
    if (!visible()) return;
    const date = new Date(), now = performance.now();
    canvasTime += Math.min(.15, (now - lastTick) / 1000);
    lastTick = now;
    art.room($("room"), {...paint, ...look, time:canvasTime, roles, meeting:{start:-1},
      focus:current() ? role(current()) : -1, reduced:still, hour:date.getHours(), minute:date.getMinutes()});
    if (!still) drawing = setTimeout(animate, 100);
  }
  function motion() {
    const label = still ? "开启场景动画" : "关闭场景动画";
    $("animation").title = label;
    $("animation").setAttribute("aria-label", label);
    $("animation").innerHTML = icon(still ? "motion" : "pause");
    animate();
  }
  function pin(attr, tag, title, detail, tone = "") {
    const body = '<em class="' + tone + '">' + escapeText(tag) + '</em><span><b>' + escapeText(title) +
      '</b><small>' + escapeText(detail) + '</small></span>';
    return attr ? '<button class="pin" ' + attr + ' title="' + escapeText(detail) + '">' + body + '</button>' :
      '<div class="pin">' + body + '</div>';
  }
  function board(phase) {
    const {minutes, choices = {}} = meeting;
    const final = atEnd() && !running() && minutes;
    const pins = [];
    if (final) {
      for (const risk of (minutes.risks || []).slice(0, 3)) {
        const id = risk.refs?.[0];
        pins.push(pin(id ? 'data-file="' + escapeText(id) + '"' : "",
          risk.priority || "风险", risk.title, risk.detail, "risk"));
      }
      if (!pins.length) pins.push(pin("", "结论", minutes.verdict, minutes.summary, "good"));
    } else if (turns.length) {
      // Restrict the playback board to points raised by the current position.
      for (let i = cursor; i >= 0 && pins.length < 3; i--) {
        const t = turns[i];
        pins.push(pin('data-jump="' + i + '"', name(t), t.speech, t.body, i === cursor ? "good" : ""));
      }
    } else {
      const blocked = Array.from(facts.values()).filter(f => f.status === "blocked");
      for (const f of blocked.slice(0, 3)) {
        pins.push(pin('data-file="' + escapeText(f.id) + '"', "阻塞", f.title, f.detail, "risk"));
      }
      if (!pins.length) pins.push('<p class="muted">发言后，讨论要点会显示在这里。</p>');
    }
    $("pins").innerHTML = pins.join("");
    $("boardBadge").textContent = final ? "纪要摘要" : phases[phase];
    const decisions = minutes?.decisions || [];
    const left = decisions.filter(d => !choices[d.id]).length;
    $("pending").textContent = decisions.length ? left + " 项待定" : "";
    $("choices").innerHTML = decisions.length ? decisions.map(d => {
      const selected = choices[d.id];
      return '<button class="pick-btn" data-choice="' + escapeText(d.id) + '"' +
        (running() ? ' disabled' : '') + '><span>' + escapeText(d.title) + '</span>' +
        (selected ? '<b class="chosen">已选</b>' : '<b>待定</b>') + icon("arrow") + '</button>';
    }).join("") : '<p class="muted">' + (running() ? "汇总后列出需要确认的事项。" :
      minutes ? "本次例会没有待拍板事项。" : "暂无会议纪要。") + '</p>';
  }

  function state() {
    const {phase, status, minutes, error, questions = []} = meeting;
    const live = $("liveState");
    live.hidden = status === "completed" && !error;
    live.classList.toggle("problem", !!error || status === "failed");
    if (running()) {
      const waiting = questions.filter(q => !q.answered);
      const follow = !followLive ? '<button class="textbtn" id="latest">跟到最新' + icon("next") + '</button>' : "";
      const pending = waiting.length ? " · " + waiting.length + " 个问题待回应" : "";
      live.innerHTML = '<strong>会议进行中</strong><span>' + (phases[phase] || "等待发言") +
        pending + '</span>' + follow;
      live.title = waiting.map(q => q.text).join("\n");
      if (follow) $("latest").onclick = () => {
        followLive = true;
        playing = false;
        cursor = Math.max(0, turns.length - 1);
        refresh(true);
      };
    } else {
      live.title = "";
      const label = status === "failed" ? "会议中断" : status === "cancelled" && !error ? "会议已停止" : "";
      live.textContent = [label, error].filter(Boolean).join(" · ");
    }
    $("cancel").hidden = !running();
    $("skip").hidden = !minutes;
    $("skip").innerHTML = icon("report") + (status === "completed" ? "直接看纪要" : "查看上版纪要");
    $("interject").disabled = !(status === "completed" || (running() && phase < 3));
    $("interject").title = $("interject").disabled ? "当前阶段已停止收集问题" : "向参会伙伴提问";
  }

  function controls() {
    const following = running() && followLive;
    const hasMinutes = !!meeting.minutes;
    const showReport = atEnd() && !running() && hasMinutes;
    const play = $("play");
    play.innerHTML = playing || following ? icon("pause") + "暂停" :
      showReport ? icon("report") + "纪要" : atEnd() && running() ? icon("next") + "跟随" :
      atEnd() ? icon("redo") + "重播" : icon("play") + "播放";
    play.title = following ? "暂停跟随，后台例会继续" : playing ? "暂停回放" :
      showReport ? "查看会议纪要" : atEnd() && running() ? "跟到最新发言" : "播放发言";
    play.disabled = !turns.length;
    $("rate").textContent = speed + "×";
    $("rate").disabled = !turns.length;
    $("prev").disabled = cursor === 0;
    $("next").disabled = atEnd() && !showReport;
    $("next").title = showReport ? "查看纪要" : "下一条发言";
    $("next").setAttribute("aria-label", $("next").title);
    $("transcript").disabled = !turns.length;
    $("position").textContent = number(turns.length ? cursor + 1 : 0) + " / " + number(turns.length);
    const seek = $("seek");
    seek.max = Math.max(1, turns.length);
    seek.value = cursor + 1;
    seek.disabled = turns.length < 2;
    seek.setAttribute("aria-valuetext", current() ?
      "第 " + (cursor + 1) + " 条，" + name(current()) + "，" + current().speech : "暂无发言");
  }

  function scrollCurrent() {
    const feed = $("feed"), row = feed.querySelector(".now");
    if (!row) return;
    // Start at the top of a long response instead of hiding its first lines.
    feed.scrollTop = Math.min(feed.scrollHeight - feed.clientHeight,
      row.getBoundingClientRect().top - feed.getBoundingClientRect().top + feed.scrollTop - 14);
    feed.classList.toggle("scrolled", feed.scrollTop > 8);
  }
  function renderFeed() {
    const feed = $("feed");
    if (turns.length) {
      feed.innerHTML = turns.slice(0, cursor + 1).map((t,i) => turnHTML(t,i)).join("");
      faces(feed);
      scrollCurrent();
    } else {
      feed.innerHTML = '<p class="empty">' + (running() ? "正在等待第一条发言，可先查看会议资料。" :
        "本次例会还没有收到发言。") + '</p>';
    }
    $("follow").hidden = true;
  }
  function refresh(redraw) {
    const t = current();
    const phase = running() && followLive ? meeting.phase : (t?.phase ?? meeting.phase);
    phaseButtons.forEach((b,i) => {
      b.disabled = !turns.some(turn => turn.phase === i);
      b.classList.toggle("past", i < phase);
      b.setAttribute("aria-current", i === phase ? "step" : "false");
      b.firstElementChild.innerHTML = i < phase ? icon("check") : i + 1;
      if (i) b.previousElementSibling.classList.toggle("past", i <= phase);
    });
    seats.forEach((b,i) => b.setAttribute("aria-current", i === t?.who ? "true" : "false"));
    $("speech").hidden = !t;
    $("speech").innerHTML = t ? icon("wave") + "<span>" + escapeText(t.speech) + "</span>" : "";
    $("speech").title = t?.speech || "";
    $("topic").textContent = t?.topic || phases[t?.phase ?? phase] || "";
    board(phase);
    state();
    controls();
    if (redraw || !t) renderFeed();
    positionSpeech();
    animate();
    if (redraw || !timer) schedule();
  }

  function advance() {
    if (atEnd()) {
      playing = false;
      if (!running() && meeting.minutes) return onReport();
      followLive = running();
    } else cursor++;
    refresh(true);
  }
  function schedule() {
    clearTimeout(timer);
    if (!playing || !visible() || !current()) return;
    const text = (current().body || "") + (current().question || "");
    const ms = Math.max(4900, Math.min(22000, 1300 + text.length * 110));
    timer = setTimeout(advance, ms / speed);
  }
  function pause() {
    playing = followLive = false;
    clearTimeout(timer);
    if (meeting) {
      controls();
      state();
    }
  }
  function go(index) {
    if (!turns.length || !Number.isInteger(index) || index < 0 || index >= turns.length) return;
    playing = followLive = false;
    cursor = index;
    refresh(true);
  }
  function hide() {
    active = playing = false;
    clearTimeout(timer);
    clearTimeout(drawing);
  }
  function update(next) {
    const reset = !meeting || meeting.id !== next.id || meeting.project !== next.project;
    const entering = !active || reset;
    // The service appends turns to a frozen snapshot. An unchanged poll should
    // not restart a replay timer, steal focus or move the transcript.
    const stamp = JSON.stringify([next.status, next.phase, next.turns.length, next.error,
      next.choices, next.questions, !!next.minutes]);
    if ($("liveState").dataset.retry) {
      delete $("liveState").dataset.retry;
      if (active) state();
    }
    if (!entering && stamp === lastUpdate) return;
    lastUpdate = stamp;
    const oldCursor = cursor, hadTurns = turns.length > 0;
    const rejoin = entering || (!running() && atEnd() && next.status === "running");
    meeting = next;
    turns = meeting.turns;
    active = true;
    if (reset) {
      speed = 1;
      playing = false;
      cursor = 0;
    }
    if (entering) {
      facts = new Map((meeting.snapshot?.facts || []).map(f => [f.id, f]));
      $("progress").innerHTML = progress(meeting.snapshot?.counts);
      wardrobe();
      motion();
    }
    if (rejoin) followLive = running();
    if (followLive && !playing && !$("modal").open) cursor = atLatest();
    cursor = Math.min(cursor, atLatest());
    refresh(entering || !hadTurns || oldCursor !== cursor);
  }
  function modal(title, safeHtml) {
    const m = $("modal");
    if (!m.open) modalFrom = document.activeElement;
    $("modalTitle").textContent = title;
    $("content").innerHTML = safeHtml;
    faces($("content"));
    if (!m.open) m.showModal();
    $("dismiss").focus({preventScroll:true});
    m.scrollTop = 0;
    schedule();
    animate();
  }
  function closeModal(resume = true) {
    if (!$("modal").open) return;
    $("modal").close();
    if (modalFrom?.isConnected) modalFrom.focus({preventScroll:true});
    if (!resume) pause();
    if (active && followLive && !atEnd()) {
      cursor = atLatest();
      refresh(true);
    } else {
      schedule();
      animate();
    }
  }
  function toast(message) {
    $("toast").textContent = message;
    $("toast").hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {$("toast").hidden = true}, 3500);
  }
  function log(who) {
    let phase = -1, html = "";
    turns.forEach((t,i) => {
      if (who != null && t.who !== who) return;
      if (phase !== t.phase) {
        phase = t.phase;
        html += '<h3 class="loggroup">' + phases[t.phase] + '</h3>';
      }
      html += turnHTML(t, i, true);
    });
    modal(who == null ? "完整发言 · " + turns.length + " 轮" : people[who][0] + "的发言",
      html || '<p class="muted">目前没有发言记录。</p>');
  }

  $("sources").onclick = () => onSources();
  $("skip").onclick = () => onReport();
  $("cancel").onclick = () => onCancel();
  $("interject").onclick = () => onInterject();
  $("transcript").onclick = () => log();
  $("prev").onclick = () => go(cursor - 1);
  $("next").onclick = () => atEnd() ? onReport() : go(cursor + 1);
  $("seek").oninput = e => go(+e.target.value - 1);
  $("play").onclick = () => {
    if (playing || (running() && followLive)) return pause();
    if (atEnd() && running()) {
      followLive = true;
      return refresh(true);
    }
    if (atEnd() && meeting.minutes) return onReport();
    if (atEnd()) cursor = 0;
    playing = true;
    refresh(true);
  };
  $("rate").onclick = () => {
    speed = speed === 1 ? 1.5 : speed === 1.5 ? 2 : 1;
    controls();
    schedule();
  };
  $("animation").onclick = () => { still = !still; motion() };
  $("dismiss").onclick = () => closeModal();
  $("modal").oncancel = e => {e.preventDefault(); closeModal()};
  $("modal").onclick = e => {
    if (e.target !== $("modal")) return;
    const b = $("modal").getBoundingClientRect();
    if (e.clientX < b.left || e.clientX > b.right || e.clientY < b.top || e.clientY > b.bottom) closeModal();
  };
  $("follow").onclick = () => {
    scrollCurrent();
    $("follow").hidden = true;
  };
  $("feed").onscroll = () => {
    const f = $("feed");
    if (!visible()) return;
    f.classList.toggle("scrolled", f.scrollTop > 8);
    const row = f.querySelector(".now");
    const away = row && row.getBoundingClientRect().top > f.getBoundingClientRect().top + 24 &&
      f.scrollHeight - f.scrollTop - f.clientHeight > 24;
    $("follow").hidden = !away;
    if (away && (playing || followLive)) pause();
  };
  window.addEventListener("resize", () => {
    positionSpeech();
    if (visible()) scrollCurrent();
  });
  document.addEventListener("visibilitychange", () => {schedule(); animate()});
  reduce.addEventListener("change", () => {still = reduce.matches; if (still) pause(); motion()});
  document.addEventListener("keydown", e => {
    if (!visible() || e.altKey || e.metaKey || e.ctrlKey ||
      e.target.closest("button,input,textarea,summary,a,select")) return;
    if (e.code === "Space") {e.preventDefault(); $("play").click()}
    if (e.key === "ArrowLeft") $("prev").click();
    if (e.key === "ArrowRight") $("next").click();
  });

  return {update, go, position, pause, hide, project, log, modal, closeModal, toast, icon,
    turnHTML, faces, people, phases, progress, escapeText};
};
