/**
 * TDTU AutoReg Frontend (Modular ES6, zero external dependencies).
 * Connects to local Python server REST API + SSE stream.
 */

const state = {
  mode: "sandbox",
  authenticated: false,
  profile: null,
  shifts: {},
  days: {},
  courses: [],
  studyPlan: [],
  selectedCourseCodes: new Set(["502045", "503044", "504008"]),
  registered: [],
  plans: [],
  activePlanIndex: 0,
  allowedShifts: new Set([1, 2, 3, 4]),
  preferredShifts: new Set([2, 3]),
  allowedDays: new Set([2, 3, 4, 5, 6]),
  liveTableFilter: "all",
  liveTickedSections: new Set(),
  hideFullRows: true,
  realtimeEnabled: true,
  realtimeTimer: null,
  realtimeBusy: false,
  lastSyncedAt: "",
  eventSource: null,
};

const $ = (id) => document.getElementById(id);

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || data.message || `Lỗi máy chủ (HTTP ${res.status})`);
  }
  return data;
}

async function withButtonLoading(btn, loadingText, fn) {
  if (!btn || btn.disabled) return;
  const orig = btn.textContent;
  btn.disabled = true;
  btn.textContent = loadingText;
  try {
    return await fn();
  } catch (err) {
    showToast(err.message || "Có lỗi xảy ra, vui lòng thử lại!", "error");
    throw err;
  } finally {
    btn.disabled = false;
    btn.textContent = orig;
  }
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function showToast(message, type = "info") {
  const container = $("toastContainer");
  if (!container) return;
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transition = "opacity 0.25s";
    setTimeout(() => el.remove(), 260);
  }, 3200);
}

function applyTheme(theme) {
  const isDark = theme === "dark";
  document.documentElement.setAttribute("data-theme", isDark ? "dark" : "light");
  localStorage.setItem("dkmh_flash_theme", isDark ? "dark" : "light");
  const btn = $("btnThemeToggle");
  if (btn) btn.textContent = isDark ? "☀️ Sáng" : "🌙 Tối";
}

function updateStats(runnerStatus = null) {
  const selEl = $("statSelected");
  const credEl = $("statPlannedCredits");
  const regEl = $("statRegistered");
  if (selEl) {
    const count = state.mode === "live" && !state.courses.length && state.studyPlan.length
      ? state.studyPlan.length
      : state.selectedCourseCodes.size;
    selEl.textContent = `${count} môn`;
  }
  if (credEl) {
    let credits = 0;
    if (state.courses.length) {
      for (const c of state.courses) {
        if (state.selectedCourseCodes.has(c.code)) credits += c.credits || 0;
      }
    } else if (state.studyPlan.length) {
      credits = state.studyPlan.reduce((sum, item) => sum + (item.credits || 0), 0);
    }
    credEl.textContent = `${credits} TC`;
  }
  if (regEl) {
    regEl.textContent = `${state.registered.length} môn`;
  }
  if (runnerStatus) {
    const dot = $("statSniperDot");
    const txt = $("statSniperText");
    if (dot && txt) {
      dot.className = "pulse-dot";
      if (runnerStatus === "running") {
        dot.classList.add("active");
        txt.textContent = "Đang đăng ký...";
      } else if (runnerStatus === "sniping") {
        dot.classList.add("sniping");
        txt.textContent = "Đang săn lớp!";
      } else if (runnerStatus === "completed") {
        dot.classList.add("active");
        txt.textContent = "Hoàn tất";
      } else if (runnerStatus === "stopped") {
        txt.textContent = "Đã dừng";
      } else {
        txt.textContent = "Sẵn sàng";
      }
    }
  }
}

function getPreferencesPayload() {
  const allDays = [2, 3, 4, 5, 6, 7];
  const allowedDays = allDays.filter((d) => state.allowedDays.has(d));
  const avoidDays = allDays.filter((d) => !state.allowedDays.has(d));
  return {
    allowed_shifts: [...state.allowedShifts].sort((a, b) => a - b),
    preferred_shifts: [...state.preferredShifts].sort((a, b) => a - b),
    allowed_days: allowedDays.length ? allowedDays : allDays,
    avoid_days: avoidDays,
    strategy: $("strategySelect").value,
    include_full_for_snipe: $("chkIncludeFull").checked,
    max_results: 3,
  };
}

function renderModeUI() {
  $("btnModeSandbox").classList.toggle("active", state.mode === "sandbox");
  $("btnModeLive").classList.toggle("active", state.mode === "live");

  const isLive = state.mode === "live";
  $("loginModeBadge").textContent = isLive
    ? "Chế độ Kết nối thật TDTU (Tự động đăng nhập & lấy Token SSO)"
    : "Chế độ Mô phỏng TDTU (Sandbox — Chạy thử ngay)";
  $("loginModeBadge").className = isLive ? "pill pill-red" : "pill pill-blue";
  $("advancedLiveAuth").classList.toggle("hidden", !isLive);
  $("btnQuickDemo").classList.toggle("hidden", isLive);
  $("sandboxTools").classList.toggle("hidden", isLive);
  $("liveTools").classList.toggle("hidden", !isLive);
}

function renderAuthViews() {
  renderModeUI();
  if (state.authenticated && state.profile) {
    $("loginView").classList.add("hidden");
    $("dashboardView").classList.remove("hidden");
    $("userChip").classList.remove("hidden");
    const connPrefix = state.mode === "live" ? "🟢 Đã kết nối • " : "🔵 Mô phỏng • ";
    $("userLabel").textContent = `${connPrefix}${state.profile.mssv} • ${state.profile.semester}`;

    const banner = $("connectionBanner");
    const bText = $("connectionBannerText");
    const bBadge = $("connectionBannerBadge");
    if (banner && bText && bBadge) {
      if (state.mode === "live") {
        banner.style.background = "#f0fdf4";
        banner.style.border = "1px solid #86efac";
        banner.style.color = "#14532d";
        bText.textContent = `🟢 ĐÃ KẾT NỐI THẬT CỔNG TDTU • ${state.profile.full_name} (${state.profile.mssv}) • ${state.profile.faculty} • ${state.profile.semester}`;
        bBadge.textContent = "TDTU LIVE";
        bBadge.className = "pill pill-green";
      } else {
        banner.style.background = "#eff6ff";
        banner.style.border = "1px solid #bfdbfe";
        banner.style.color = "#1e3a8a";
        bText.textContent = `🔵 Đang ở Chế độ Mô phỏng TDTU (Sandbox) • ${state.profile.full_name} — Chuyển sang "TDTU Live" ở góc trên để kết nối cổng thật.`;
        bBadge.textContent = "SANDBOX";
        bBadge.className = "pill pill-blue";
      }
    }
  } else {
    $("loginView").classList.remove("hidden");
    $("dashboardView").classList.add("hidden");
    $("userChip").classList.add("hidden");
  }
}

function renderPreferenceChips() {
  const allowedWrap = $("allowedShiftsGrid");
  const prefWrap = $("preferredShiftsGrid");
  allowedWrap.innerHTML = "";
  prefWrap.innerHTML = "";

  for (let s = 1; s <= 5; s++) {
    const info = state.shifts[String(s)] || { label: `Ca ${s}`, time: "" };

    const btnAllowed = document.createElement("button");
    btnAllowed.type = "button";
    btnAllowed.className = `toggle-chip ${state.allowedShifts.has(s) ? "active" : ""}`;
    btnAllowed.innerHTML = `<strong>${escapeHtml(info.label)}</strong><span>${escapeHtml(info.time)}</span>`;
    btnAllowed.onclick = () => {
      if (state.allowedShifts.has(s) && state.allowedShifts.size > 1) {
        state.allowedShifts.delete(s);
        state.preferredShifts.delete(s);
      } else {
        state.allowedShifts.add(s);
      }
      renderPreferenceChips();
    };
    allowedWrap.appendChild(btnAllowed);

    const btnPref = document.createElement("button");
    btnPref.type = "button";
    btnPref.className = `toggle-chip ${state.preferredShifts.has(s) ? "active-pref" : ""}`;
    btnPref.innerHTML = `<strong>Ưu tiên ${escapeHtml(info.label)}</strong><span>${escapeHtml(info.session || "")}</span>`;
    btnPref.onclick = () => {
      if (state.preferredShifts.has(s)) {
        state.preferredShifts.delete(s);
      } else {
        state.preferredShifts.add(s);
        state.allowedShifts.add(s);
      }
      renderPreferenceChips();
    };
    prefWrap.appendChild(btnPref);
  }

  const dayWrap = $("allowedDaysGrid");
  dayWrap.innerHTML = "";
  for (let d = 2; d <= 7; d++) {
    const label = state.days[String(d)] || `Thứ ${d}`;
    const btnDay = document.createElement("button");
    btnDay.type = "button";
    btnDay.className = `toggle-chip ${state.allowedDays.has(d) ? "active" : ""}`;
    btnDay.innerHTML = `<strong>${escapeHtml(label)}</strong><span>${state.allowedDays.has(d) ? "Có học" : "Nghỉ"}</span>`;
    btnDay.onclick = () => {
      if (state.allowedDays.has(d) && state.allowedDays.size > 1) {
        state.allowedDays.delete(d);
      } else {
        state.allowedDays.add(d);
      }
      renderPreferenceChips();
    };
    dayWrap.appendChild(btnDay);
  }
}

function renderCourses() {
  const q = $("courseSearch").value.trim().toLowerCase();
  const list = $("courseList");
  list.innerHTML = "";

  const registeredCodes = new Set(state.registered.map((r) => r.course_code));
  const filtered = state.courses.filter((c) => {
    if (state.hideFullRows && c.open_sections === 0 && !registeredCodes.has(c.code) && !state.selectedCourseCodes.has(c.code)) {
      return false;
    }
    return (
      !q ||
      c.code.toLowerCase().includes(q) ||
      c.name.toLowerCase().includes(q) ||
      c.faculty.toLowerCase().includes(q)
    );
  });

  // Only count selected courses that actually exist in the current mode's catalog
  const availableCodes = new Set(state.courses.map((c) => c.code));
  for (const code of [...state.selectedCourseCodes]) {
    if (!availableCodes.has(code)) {
      state.selectedCourseCodes.delete(code);
    }
  }

  $("selectedCountBadge").textContent = `${state.selectedCourseCodes.size} môn`;

  if (!filtered.length) {
    if (state.mode === "live" && state.studyPlan.length) {
      const spFiltered = state.studyPlan.filter(
        (c) => !q || c.code.toLowerCase().includes(q) || c.name.toLowerCase().includes(q)
      );
      $("selectedCountBadge").textContent = `${state.studyPlan.length} môn KHHT`;
      for (const item of spFiltered) {
        const div = document.createElement("div");
        div.className = "course-item";
        div.innerHTML = `
          <div>
            <div class="course-title">${escapeHtml(item.code)} — ${escapeHtml(item.name)}</div>
            <div class="course-meta">
              <span>${item.credits} TC</span>
              <span style="color:#15803d;font-weight:700">• ${item.allowed ? "KHHT Đã duyệt" : "Chưa duyệt"}</span>
              <span>• Chờ mở ĐKMH</span>
            </div>
          </div>
        `;
        list.appendChild(div);
      }
      updateStats();
      return;
    }
    list.innerHTML =
      state.mode === "live"
        ? `<div class="log-empty">${
            state.courses.length
              ? "Tất cả các môn hiện đang hết chỗ (đang bật 'Ẩn lớp hết chỗ'). Bỏ tick 'Ẩn lớp hết chỗ' ở bảng trên nếu muốn chọn để Auto-Sniper săn chỗ."
              : "Hiện cổng TDTU đang ngoài đợt mở ĐKMH hoặc đã hết hạn nên không có môn đang mở."
          }</div>`
        : `<div class="log-empty">Không tìm thấy môn học phù hợp.</div>`;
    updateStats();
    return;
  }

  for (const c of filtered) {
    const isChecked = state.selectedCourseCodes.has(c.code);
    const isReg = registeredCodes.has(c.code);
    const item = document.createElement("label");
    item.className = `course-item ${isChecked ? "selected" : ""}`;
    item.innerHTML = `
      <input type="checkbox" ${isChecked ? "checked" : ""} />
      <div>
        <div class="course-title">${escapeHtml(c.code)} — ${escapeHtml(c.name)}</div>
        <div class="course-meta">
          ${c.credits > 0 ? `<span>${c.credits} TC</span><span>•</span>` : ""}
          <span style="${c.open_sections === 0 ? "color:#dc2626;font-weight:700;" : "color:#15803d;font-weight:600;"}">${
            c.open_sections === 0 ? `🔴 Hết chỗ (0/${c.total_sections})` : `${c.open_sections}/${c.total_sections} nhóm còn chỗ`
          }</span>
          ${c.has_lab ? "<span>• Có Thực hành</span>" : ""}
          ${isReg ? '<span style="color:#15803d;font-weight:700">• Đã ĐK</span>' : ""}
        </div>
      </div>
    `;
    const checkbox = item.querySelector("input");
    checkbox.addEventListener("change", () => {
      if (checkbox.checked) state.selectedCourseCodes.add(c.code);
      else state.selectedCourseCodes.delete(c.code);
      renderCourses();
    });
    list.appendChild(item);
  }
  updateStats();
}

function showLiveTableBanner(message, kind = "info") {
  const banner = $("liveTableResultBanner");
  if (!banner) return;
  banner.textContent = message;
  banner.className = `alert ${kind === "error" ? "alert-error" : kind === "warn" ? "alert-warn" : ""}`;
  if (kind === "success") {
    banner.style.background = "#dcfce7";
    banner.style.color = "#166534";
    banner.style.borderColor = "#86efac";
  } else {
    banner.style.background = "";
    banner.style.color = "";
    banner.style.borderColor = "";
  }
  banner.classList.remove("hidden");
}

function renderLiveTdtuTable() {
  const tbody = $("tdtuLiveTableBody");
  if (!tbody) return;
  tbody.innerHTML = "";

  const q = ($("liveTableSearch")?.value || "").trim().toLowerCase();
  const regIds = new Set(state.registered.map((r) => r.section_id));

  // Flatten all sections in exact order returned by TDTU
  const allRows = [];
  for (const c of state.courses) {
    for (const sec of c.sections || []) {
      allRows.push(sec);
    }
  }

  // Prune ticked sections that no longer exist or are already enrolled
  const validIds = new Set(allRows.map((s) => s.section_id));
  for (const sid of [...state.liveTickedSections]) {
    if (!validIds.has(sid) || regIds.has(sid)) {
      state.liveTickedSections.delete(sid);
    }
  }

  let hiddenFullCount = 0;
  const filtered = allRows.filter((sec) => {
    const isEnrolled = sec.is_checked || regIds.has(sec.section_id);
    if (state.liveTableFilter === "checked") {
      if (!isEnrolled) return false;
    } else if (state.liveTableFilter === "open") {
      if (sec.is_full) {
        hiddenFullCount++;
        return false;
      }
    } else if (state.hideFullRows && sec.is_full && !isEnrolled) {
      hiddenFullCount++;
      return false;
    }
    if (!q) return true;
    const grp = sec.lab_id ? `${sec.group_id}.${sec.lab_id}` : sec.group_id;
    const hay = `${sec.course_code} ${sec.course_name} ${grp} ${sec.raw_schedule || ""} ${(sec.slots || [])
      .map((sl) => `${sl.day_label} ${sl.shift_label} ${sl.room}`)
      .join(" ")}`.toLowerCase();
    return hay.includes(q);
  });

  if ($("liveTableCountBadge")) {
    $("liveTableCountBadge").textContent =
      hiddenFullCount > 0
        ? `${filtered.length} khả dụng (đã ẩn ${hiddenFullCount} lớp hết chỗ)`
        : `${filtered.length}/${allRows.length} nhóm lớp`;
  }
  if ($("liveTickCount")) {
    $("liveTickCount").textContent = String(state.liveTickedSections.size);
  }
  if ($("btnLiveTableRegisterChecked")) {
    $("btnLiveTableRegisterChecked").disabled = state.liveTickedSections.size === 0;
  }

  // Render bottom-right TDTU-style dark summary box ("Các môn học đang lựa chọn / đã đăng ký")
  const summaryEl = $("tdtuSelectedSummaryList");
  if (summaryEl) {
    const enrolledList = state.registered.length
      ? state.registered
      : allRows.filter((s) => s.is_checked);
    if (!enrolledList.length) {
      summaryEl.innerHTML = `<span style="color:#94a3b8;">Chưa có môn nào được đăng ký.</span>`;
    } else {
      summaryEl.innerHTML = enrolledList
        .map(
          (s) =>
            `<div class="tdtu-selected-item"><span>${escapeHtml(s.course_name)}</span><span style="color:#93c5fd;">${escapeHtml(s.course_code)} - N${escapeHtml(s.group_id)}</span></div>`
        )
        .join("");
    }
  }

  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="9" style="text-align:center; padding:18px; color:#64748b;">${
      allRows.length
        ? "Không có nhóm lớp nào khớp bộ lọc hiện tại."
        : state.mode === "live"
          ? "Chưa có dữ liệu bảng ĐKMH từ web trường. Bấm '↻ Quét lại web TDTU ngay' khi cổng mở."
          : "Chưa có dữ liệu môn học."
    }</td></tr>`;
    return;
  }

  for (const sec of filtered) {
    const isEnrolled = Boolean(sec.is_checked || regIds.has(sec.section_id));
    const isTicked = state.liveTickedSections.has(sec.section_id);
    const grp = sec.lab_id ? `${sec.group_id}.${sec.lab_id}` : sec.group_id;
    const capCls = sec.is_full ? "tdtu-cap-full" : "tdtu-cap-open";
    const parsedSlots = (sec.slots || [])
      .map((sl) => `${sl.day_label} ${sl.shift_label}${sl.room && sl.room !== "TDTU" ? ` (${sl.room})` : ""}`)
      .join(" | ");
    const rawSched = sec.raw_schedule || parsedSlots || "Chưa có lịch";

    const tr = document.createElement("tr");
    if (isEnrolled) tr.className = "row-enrolled";
    else if (isTicked) tr.className = "row-ticked";

    let actionHtml = "";
    if (isEnrolled) {
      actionHtml = sec.is_disabled
        ? `<span class="pill pill-gray">Đã khóa</span>`
        : `<button type="button" class="btn btn-danger btn-xs" data-act="drop">Hủy</button>`;
    } else if (!sec.is_full) {
      actionHtml = `<button type="button" class="btn btn-primary btn-xs" data-act="reg">Đăng ký</button>`;
    } else {
      actionHtml = `<button type="button" class="btn btn-secondary btn-xs" data-act="snipe">Săn chỗ</button>`;
    }

    tr.innerHTML = `
      <td class="col-chk">
        <input type="checkbox" class="live-row-chk" ${isEnrolled || isTicked ? "checked" : ""} ${
          isEnrolled || sec.is_disabled ? "disabled" : ""
        } />
      </td>
      <td class="col-chk">
        <input type="checkbox" disabled ${sec.waitlist_checked ? "checked" : ""} title="ĐK nhóm đầy sĩ số" />
      </td>
      <td class="col-code">${escapeHtml(sec.course_code)}</td>
      <td class="col-name">${escapeHtml(sec.course_name)}</td>
      <td class="col-grp">${escapeHtml(grp)}</td>
      <td class="col-cap"><span class="${capCls}">${sec.enrolled}/${sec.capacity}</span></td>
      <td class="col-wl">${sec.waitlist_count ?? 0}</td>
      <td class="col-sched">
        <div>${escapeHtml(rawSched)}</div>
        ${sec.raw_schedule && parsedSlots ? `<span class="tdtu-sched-parsed">${escapeHtml(parsedSlots)}</span>` : ""}
      </td>
      <td class="col-act">${actionHtml}</td>
    `;

    const chk = tr.querySelector(".live-row-chk");
    if (chk && !chk.disabled) {
      chk.addEventListener("change", () => {
        if (chk.checked) state.liveTickedSections.add(sec.section_id);
        else state.liveTickedSections.delete(sec.section_id);
        renderLiveTdtuTable();
      });
    }

    const actBtn = tr.querySelector("button[data-act]");
    if (actBtn) {
      actBtn.addEventListener("click", async () => {
        const act = actBtn.dataset.act;
        if (act === "reg") {
          const t0 = performance.now();
          showLiveTableBanner(`⏳ Đang quét toàn bộ web TDTU & tự động xác nhận ĐK lớp ${sec.section_id}...`, "warn");
          await withButtonLoading(actBtn, "Đang ĐK...", async () => {
            const res = await api("/api/register-batch", {
              method: "POST",
              body: JSON.stringify({ section_ids: [sec.section_id] }),
            });
            const secElapsed = ((performance.now() - t0) / 1000).toFixed(1);
            if (res.needs_verification) {
              openVerifyModal(res.challenge || { section_id: sec.section_id, needs_captcha: true });
            }
            const ok = Boolean(res.success);
            const failDetail = (res.failed || []).map((f) => f.message).filter(Boolean).join("; ");
            const msg = failDetail || res.message || (ok ? "Đăng ký thành công!" : "Chưa đăng ký được.");
            showLiveTableBanner(
              ok
                ? `✅ ĐĂNG KÝ & XÁC NHẬN THÀNH CÔNG (${secElapsed}s): ${sec.section_id} — Đã chuyển nền xám & thêm vào mục Đã đăng ký!`
                : `❌ CHƯA ĐĂNG KÝ ĐƯỢC (${secElapsed}s): ${msg}`,
              ok ? "success" : "error"
            );
            showToast(msg, ok ? "success" : "warn");
            await refreshPortalData(false);
          });
        } else if (act === "drop") {
          const t0 = performance.now();
          showLiveTableBanner(`⏳ Đang gửi lệnh hủy lớp ${sec.section_id} lên cổng TDTU...`, "warn");
          await withButtonLoading(actBtn, "Đang hủy...", async () => {
            try {
              const res = await api("/api/drop", {
                method: "POST",
                body: JSON.stringify({ section_id: sec.section_id }),
              });
              const secElapsed = ((performance.now() - t0) / 1000).toFixed(1);
              const ok = Boolean(res.success);
              const msg = res.message || (ok ? "Đã hủy môn!" : "Chưa hủy được.");
              showLiveTableBanner(
                ok ? `✅ ĐÃ HỦY THÀNH CÔNG (${secElapsed}s): ${msg}` : `❌ CHƯA HỦY ĐƯỢC (${secElapsed}s): ${msg}`,
                ok ? "success" : "error"
              );
              showToast(msg, ok ? "success" : "warn");
            } catch (err) {
              const secElapsed = ((performance.now() - t0) / 1000).toFixed(1);
              showLiveTableBanner(`❌ CHƯA HỦY ĐƯỢC (${secElapsed}s): ${err.message}`, "error");
              throw err;
            } finally {
              await refreshPortalData(false);
            }
          });
        } else if (act === "snipe") {
          state.selectedCourseCodes.add(sec.course_code);
          if ($("chkIncludeFull")) $("chkIncludeFull").checked = true;
          renderCourses();
          showToast(`Đã chọn môn ${sec.course_code} vào mục Xếp lịch / Auto-Sniper!`, "info");
          $("secShifts")?.scrollIntoView({ behavior: "smooth" });
        }
      });
    }

    tbody.appendChild(tr);
  }
}

function renderTimetable() {
  const tbody = $("timetableBody");
  tbody.innerHTML = "";

  const activePlan = state.plans[state.activePlanIndex] || null;

  // Build map (day, shift) -> list of slot entries
  const cellMap = new Map();
  const addSlot = (sec, slot, isRegistered) => {
    const key = `${slot.day}-${slot.shift}`;
    if (!cellMap.has(key)) cellMap.set(key, []);
    cellMap.get(key).push({ sec, slot, isRegistered });
  };

  for (const reg of state.registered) {
    for (const slot of reg.slots) addSlot(reg, slot, true);
  }
  if (activePlan) {
    for (const sec of activePlan.sections) {
      for (const slot of sec.slots) addSlot(sec, slot, false);
    }
  }

  for (let shift = 1; shift <= 5; shift++) {
    const info = state.shifts[String(shift)] || { label: `Ca ${shift}`, time: "" };
    const tr = document.createElement("tr");
    tr.innerHTML = `<td class="shift-col">${escapeHtml(info.label)}<span class="shift-time">${escapeHtml(info.time)}</span></td>`;

    for (let day = 2; day <= 7; day++) {
      const td = document.createElement("td");
      const items = cellMap.get(`${day}-${shift}`) || [];
      for (const { sec, slot, isRegistered } of items) {
        const div = document.createElement("div");
        const cls = [
          "slot-card",
          `kind-${slot.kind}`,
          isRegistered ? "is-registered" : "",
          !isRegistered && sec.is_full ? "is-full" : "",
        ].join(" ");
        div.className = cls;
        const badge = isRegistered ? "Đã ĐK" : sec.is_full ? "ĐẦY • Săn" : `Còn ${sec.remaining}`;
        div.innerHTML = `
          <strong>${escapeHtml(sec.course_code)} (${escapeHtml(slot.kind)})</strong>
          <div>${escapeHtml(sec.course_name)}</div>
          <div class="muted">N${escapeHtml(sec.group_id)}${sec.lab_id ? `-T${escapeHtml(sec.lab_id)}` : ""} • ${escapeHtml(slot.room)} • ${badge}</div>
        `;
        td.appendChild(div);
      }
      tr.appendChild(td);
    }
    tbody.appendChild(tr);
  }

  // Render plan tabs and section list
  const tabs = $("planTabs");
  tabs.innerHTML = "";
  const secList = $("planSectionList");
  secList.innerHTML = "";

  if (!activePlan) {
    $("planMeta").textContent = "Chọn môn học ở cột trái rồi bấm 'Tìm phương án lịch tối ưu'.";
    $("btnStartAutoReg").disabled = true;
    return;
  }

  state.plans.forEach((plan, idx) => {
    const btn = document.createElement("button");
    btn.className = `plan-tab ${idx === state.activePlanIndex ? "active" : ""}`;
    btn.textContent = `Phương án #${plan.rank} (${plan.score}đ)`;
    btn.onclick = () => {
      state.activePlanIndex = idx;
      renderTimetable();
    };
    tabs.appendChild(btn);
  });

  $("planMeta").textContent = `${activePlan.summary} • Tổng ${activePlan.total_credits} tín chỉ (${activePlan.study_day_labels.join(", ")})`;
  $("btnStartAutoReg").disabled = false;

  for (const sec of activePlan.sections) {
    const row = document.createElement("div");
    row.className = "plan-sec-row";
    const slotText = sec.slots
      .map((sl) => `${sl.day_label} ${sl.shift_label} (${sl.kind}, ${sl.room})`)
      .join(" | ");
    const statusPill = sec.is_full
      ? `<span class="pill pill-warn">Đầy (${sec.enrolled}/${sec.capacity}) • Sẽ săn</span>`
      : `<span class="pill pill-green">Còn ${sec.remaining}/${sec.capacity} chỗ</span>`;
    row.innerHTML = `
      <div>
        <strong>${escapeHtml(sec.course_code)} — ${escapeHtml(sec.course_name)}</strong>
        <div class="muted small">Nhóm ${escapeHtml(sec.group_id)}${sec.lab_id ? ` • Tổ ${escapeHtml(sec.lab_id)}` : ""} • ${escapeHtml(sec.lecturer)} • ${escapeHtml(slotText)}</div>
      </div>
      <div class="btn-row" style="align-items:center;">
        ${statusPill}
        <button class="btn btn-secondary btn-xs btn-reg-one" ${sec.is_full ? "disabled" : ""}>Đăng ký lẻ</button>
      </div>
    `;
    const btnOne = row.querySelector(".btn-reg-one");
    if (btnOne) {
      btnOne.onclick = async () => {
        try {
          const res = await api("/api/register", {
            method: "POST",
            body: JSON.stringify({ section_id: sec.section_id }),
          });
          showToast(res.message || "Đăng ký thành công!", "success");
          await refreshPortalData(false);
        } catch (err) {
          showToast(err.message, "error");
        }
      };
    }
    secList.appendChild(row);
  }
}

function renderRegistered() {
  const wrap = $("registeredList");
  const totalCredits = state.registered.reduce((acc, s) => acc + (s.credits || 0), 0);
  $("registeredCreditsBadge").textContent = `${totalCredits} tín chỉ`;

  if (!state.registered.length) {
    wrap.innerHTML = `<div class="log-empty">Bạn chưa đăng ký môn nào trong học kỳ này.</div>`;
    return;
  }

  wrap.innerHTML = "";
  for (const sec of state.registered) {
    const slotText = sec.slots.map((sl) => `${sl.day_label} ${sl.shift_label}`).join(", ");
    const item = document.createElement("div");
    item.className = "reg-item";
    item.innerHTML = `
      <div>
        <strong>${escapeHtml(sec.course_code)} — ${escapeHtml(sec.course_name)}</strong>
        <div class="muted small">Nhóm ${escapeHtml(sec.group_id)}${sec.lab_id ? `-T${escapeHtml(sec.lab_id)}` : ""} • ${escapeHtml(slotText)}</div>
      </div>
      <button class="btn btn-ghost btn-xs">Hủy môn</button>
    `;
    item.querySelector("button").onclick = async () => {
      try {
        await api("/api/drop", { method: "POST", body: JSON.stringify({ section_id: sec.section_id }) });
        await refreshPortalData();
      } catch (err) {
        alert(err.message);
      }
    };
    wrap.appendChild(item);
  }
}

function renderRunnerState(runner) {
  if (!runner) return;
  const badge = $("runnerBadge");
  const statusMap = {
    idle: ["Sẵn sàng", "pill-gray"],
    watching: ["Đang canh cổng mở...", "pill-blue"],
    running: ["Đang đăng ký...", "pill-blue"],
    waiting_verification: ["Chờ bạn nhập CAPTCHA!", "pill-red"],
    sniping: [`Đang săn chỗ (${runner.pending_snipe?.length || 0} lớp)...`, "pill-warn"],
    completed: ["Hoàn tất", "pill-green"],
    stopped: ["Đã dừng", "pill-red"],
  };
  const [label, cls] = statusMap[runner.status] || [runner.status, "pill-gray"];
  badge.textContent = label;
  badge.className = `pill ${cls}`;
  updateStats(runner.status);

  const active =
    runner.status === "running" ||
    runner.status === "sniping" ||
    runner.status === "watching" ||
    runner.status === "waiting_verification";
  $("btnStopAutoReg").classList.toggle("hidden", !active);
  $("btnStartAutoReg").disabled = active || !state.plans.length;

  if (runner.logs && runner.logs.length) {
    const box = $("logBox");
    box.innerHTML = runner.logs
      .map(
        (entry) =>
          `<div class="log-line log-${escapeHtml(entry.data?.level || "info")}"><span class="log-ts">[${escapeHtml(entry.ts || "")}]</span>${escapeHtml(entry.data?.message || "")}</div>`
      )
      .join("");
    box.scrollTop = box.scrollHeight;
  }
}

function connectSSE() {
  if (state.eventSource) {
    state.eventSource.close();
  }
  const es = new EventSource("/api/autoreg/events");
  es.onmessage = async (evt) => {
    try {
      const msg = JSON.parse(evt.data);
      if (msg.type === "state") {
        renderRunnerState(msg.data);
        if (state.authenticated) {
          await refreshPortalData(false);
        }
      } else if (msg.type === "verification_required") {
        openVerifyModal(msg.data);
      } else if (msg.type === "auto_logout") {
        showToast(msg.data?.message || "Đã hoàn tất đăng ký và tự động đăng xuất an toàn!", "success");
        setTimeout(() => {
          state.authenticated = false;
          state.profile = null;
          state.plans = [];
          state.studyPlan = [];
          state.courses = [];
          state.registered = [];
          $("inputPassword").value = "";
          $("inputSsoUrl").value = "";
          $("inputCookie").value = "";
          renderAuthViews();
          updateStats("idle");
        }, 2500);
      } else if (msg.type === "log") {
        const box = $("logBox");
        if (box.querySelector(".log-empty")) box.innerHTML = "";
        const line = document.createElement("div");
        line.className = `log-line log-${msg.data?.level || "info"}`;
        line.innerHTML = `<span class="log-ts">[${escapeHtml(msg.ts || "")}]</span>${escapeHtml(msg.data?.message || "")}`;
        box.appendChild(line);
        box.scrollTop = box.scrollHeight;
      }
    } catch {
      // Ignore malformed SSE keepalive
    }
  };
  state.eventSource = es;
}

function updateRealtimeBadge() {
  const badge = $("liveRealtimeBadge");
  const btn = $("btnToggleRealtime");
  if (badge) {
    const ts = state.lastSyncedAt ? ` • ${state.lastSyncedAt}` : "";
    if (state.mode !== "live") {
      badge.textContent = `🧪 Mô phỏng${ts}`;
      badge.className = "pill pill-gray";
    } else if (state.realtimeEnabled) {
      badge.textContent = `🟢 Realtime 25s${ts}`;
      badge.className = "pill pill-green";
    } else {
      badge.textContent = `⏸ Đã tạm dừng${ts}`;
      badge.className = "pill pill-warn";
    }
  }
  if (btn) {
    btn.textContent = state.realtimeEnabled ? "⏸ Tạm dừng" : "▶ Bật Realtime";
  }
}

function stopRealtimeSync() {
  if (state.realtimeTimer) {
    clearInterval(state.realtimeTimer);
    state.realtimeTimer = null;
  }
  updateRealtimeBadge();
}

function startRealtimeSync() {
  stopRealtimeSync();
  if (!state.authenticated || state.mode !== "live" || !state.realtimeEnabled) return;
  state.realtimeTimer = setInterval(async () => {
    if (!state.authenticated || state.mode !== "live" || !state.realtimeEnabled) {
      stopRealtimeSync();
      return;
    }
    if (document.hidden || state.realtimeBusy) return;
    state.realtimeBusy = true;
    try {
      await refreshPortalData(false, true);
    } finally {
      state.realtimeBusy = false;
    }
  }, 25000);
  updateRealtimeBadge();
}

async function refreshPortalData(clearWarnings = true, forceRefresh = false) {
  try {
    const coursesPath = forceRefresh ? "/api/courses?refresh=1" : "/api/courses";
    const [coursesData, regData] = await Promise.all([api(coursesPath), api("/api/registered")]);
    state.courses = coursesData.courses || [];
    state.registered = regData.registered || [];
    state.studyPlan = [];
    state.lastSyncedAt = coursesData.synced_at || new Date().toLocaleTimeString("vi-VN");
    if (clearWarnings) $("planWarnings").classList.add("hidden");
    renderCourses();
    renderLiveTdtuTable();
    renderRegistered();
    renderTimetable();
    updateRealtimeBadge();
  } catch (err) {
    state.courses = [];
    state.lastSyncedAt = new Date().toLocaleTimeString("vi-VN");
    if (state.mode === "live") {
      try {
        const sp = await api("/api/study-plan");
        state.studyPlan = sp.items || [];
      } catch {
        state.studyPlan = [];
      }
      renderCourses();
      if (err.message && (err.message.includes("HẾT HẠN") || err.message.includes("NGOÀI đợt"))) {
        showLiveTableBanner(err.message, "warn");
      }
    }
    renderLiveTdtuTable();
    updateRealtimeBadge();
    const warn = $("planWarnings");
    warn.textContent = err.message;
    warn.classList.remove("hidden");
  }
}

async function loadNews(forceRefresh = false) {
  const box = $("newsList");
  if (!box) return;
  box.innerHTML = `<div class="log-empty">⏳ Đang tải mục Thông báo từ Cổng thông tin sinh viên...</div>`;
  try {
    const data = await api(forceRefresh ? "/api/news?refresh=1" : "/api/news");
    const items = data.items || [];
    if (!items.length) {
      const portalLink = data.source_url || "https://stdportal.tdtu.edu.vn";
      box.innerHTML = `
        <div class="log-empty">
          <div>${escapeHtml(data.message || "Chưa tìm thấy thông báo mới.")}</div>
          <div style="margin-top:8px;">
            <a class="btn btn-secondary btn-xs" href="${escapeHtml(portalLink)}" target="_blank" rel="noopener noreferrer" style="text-decoration:none;">Mở trực tiếp Cổng thông báo TDTU ↗</a>
          </div>
        </div>`;
      return;
    }
    box.innerHTML = items
      .map(
        (it) => `
        <a class="news-item ${it.important ? "important" : ""}" href="${escapeHtml(it.url)}" target="_blank" rel="noopener noreferrer">
          <div class="news-title">${escapeHtml(it.title)}</div>
          <div class="news-meta">
            ${it.important ? '<span class="pill pill-red">ĐKMH / Học vụ</span>' : ""}
            ${it.date ? `<span>${escapeHtml(it.date)}</span>` : ""}
            <span>${escapeHtml(it.source)}</span>
            <span>• Xem chi tiết ↗</span>
          </div>
        </a>
      `
      )
      .join("");
  } catch (err) {
    box.innerHTML = `<div class="log-empty">❌ Lỗi tải thông báo: ${escapeHtml(err.message)}</div>`;
    showToast(`Thông báo: ${err.message}`, "error");
  }
}

async function runOptimize() {
  const codes = [...state.selectedCourseCodes];
  const warnBox = $("planWarnings");
  warnBox.classList.add("hidden");

  if (!codes.length) {
    warnBox.textContent = "Vui lòng tích chọn ít nhất 1 môn học ở cột bên trái.";
    warnBox.classList.remove("hidden");
    return false;
  }

  try {
    const data = await api("/api/schedule/optimize", {
      method: "POST",
      body: JSON.stringify({
        course_codes: codes,
        preferences: getPreferencesPayload(),
      }),
    });
    state.plans = data.plans || [];
    state.activePlanIndex = 0;

    if (data.warnings && data.warnings.length) {
      warnBox.textContent = data.warnings.join(" ");
      warnBox.classList.remove("hidden");
    }
    renderTimetable();
    return state.plans.length > 0;
  } catch (err) {
    warnBox.textContent = err.message;
    warnBox.classList.remove("hidden");
    return false;
  }
}

async function startAutoRegForActivePlan() {
  const plan = state.plans[state.activePlanIndex];
  if (!plan) return;
  const sectionIds = plan.sections.map((s) => s.section_id);
  try {
    const runner = await api("/api/autoreg/start", {
      method: "POST",
      body: JSON.stringify({
        section_ids: sectionIds,
        preferences: getPreferencesPayload(),
        auto_snipe: true,
        auto_logout_on_complete: $("chkAutoLogout") ? $("chkAutoLogout").checked : true,
        retry_interval: state.mode === "live" ? 2.5 : 1.0,
      }),
    });
    renderRunnerState(runner);
  } catch (err) {
    alert(err.message);
  }
}

async function switchMode(newMode) {
  try {
    const data = await api("/api/mode", {
      method: "POST",
      body: JSON.stringify({ mode: newMode }),
    });
    state.mode = data.mode;
    state.authenticated = data.authenticated;
    state.profile = data.profile;
    state.courses = [];
    state.registered = [];
    state.plans = [];
    state.studyPlan = [];
    state.selectedCourseCodes.clear();
    stopRealtimeSync();
    renderAuthViews();
    renderCourses();
    renderLiveTdtuTable();
    renderRegistered();
    renderTimetable();
    if (state.authenticated) {
      await refreshPortalData(true, true);
      startRealtimeSync();
      loadNews();
    }
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function handleLogin(mssv, password, cookie, ssoUrl = "") {
  const errBox = $("loginError");
  const btn = $("btnLoginSubmit");
  errBox.classList.add("hidden");
  const origText = btn ? btn.textContent : "";
  if (btn) {
    btn.disabled = true;
    btn.textContent =
      state.mode === "live"
        ? "⏳ Đang kết nối cổng TDTU (stdportal → dkmh)..."
        : "⏳ Đang vào chế độ Mô phỏng...";
  }
  try {
    const data = await api("/api/login", {
      method: "POST",
      body: JSON.stringify({ mode: state.mode, mssv, password, cookie, sso_url: ssoUrl }),
    });
    state.authenticated = true;
    state.profile = data.profile;
    state.courses = [];
    state.registered = [];
    state.plans = [];
    state.studyPlan = [];
    state.selectedCourseCodes.clear();
    renderAuthViews();
    showToast(
      state.mode === "live"
        ? `🟢 Kết nối thật thành công tới cổng TDTU (${data.profile?.mssv})!`
        : "Đã vào Chế độ Mô phỏng TDTU!",
      "success"
    );
    await refreshPortalData(true, true);
    startRealtimeSync();
    loadNews();
    if (state.mode === "sandbox") {
      await runOptimize();
    }
  } catch (err) {
    errBox.textContent = err.message || "Không thể đăng nhập. Vui lòng thử lại.";
    errBox.classList.remove("hidden");
    showToast(err.message || "Lỗi đăng nhập", "error");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = origText || "Đăng nhập & Kết nối cổng TDTU";
    }
  }
}

function openVerifyModal(challenge) {
  if (!challenge) return;
  const needsCaptcha = Boolean(challenge.needs_captcha);
  const needsPass = Boolean(challenge.needs_password);
  $("verifyCaptchaBlock").classList.toggle("hidden", !needsCaptcha);
  $("verifyPassBlock").classList.toggle("hidden", !needsPass);
  if (needsCaptcha && challenge.captcha_image) {
    $("verifyCaptchaImg").src = challenge.captcha_image;
    $("verifyCaptchaImg").classList.remove("hidden");
  } else {
    $("verifyCaptchaImg").classList.add("hidden");
  }
  const capType = challenge.captcha_type ? ` (${challenge.captcha_type})` : "";
  $("verifyDesc").textContent = challenge.section_id
    ? `Phát hiện yêu cầu xác minh${capType} cho lớp ${challenge.section_id}. Nhập nhanh rồi bấm Enter để tiếp tục!`
    : `Phát hiện yêu cầu xác minh${capType} trước khi gửi lệnh đăng ký.`;
  $("verifyModal").classList.remove("hidden");
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (AudioCtx) {
      const ctx = new AudioCtx();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.value = 880;
      gain.gain.value = 0.08;
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start();
      osc.stop(ctx.currentTime + 0.18);
    }
  } catch {
    // Ignore audio autoplay restrictions
  }
  setTimeout(() => {
    if (needsCaptcha) $("inputCaptcha").focus();
    else if (needsPass) $("inputConfirmPass").focus();
  }, 60);
}

async function openLiveConfigModal() {
  try {
    const { config } = await api("/api/config/live");
    $("cfgBaseUrl").value = config.base_url || "";
    $("cfgDkmhUrl").value = config.dkmh_base_url || "";
    $("cfgLoginPath").value = config.login_path || "";
    $("cfgCoursesPath").value = config.courses_path || "";
    $("cfgRegisterPath").value = config.register_path || "";
    $("cfgRetryInterval").value = config.min_retry_interval_seconds || 2.0;
    $("liveConfigModal").classList.remove("hidden");
  } catch (err) {
    alert(err.message);
  }
}

async function init() {
  applyTheme(localStorage.getItem("dkmh_flash_theme") || "light");

  // Bind critical login & mode handlers immediately (before any network await)
  $("btnThemeToggle").onclick = () => {
    const curr = document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
    applyTheme(curr === "dark" ? "light" : "dark");
  };
  $("btnModeSandbox").onclick = () => switchMode("sandbox");
  $("btnModeLive").onclick = () => switchMode("live");
  $("loginForm").onsubmit = (e) => {
    e.preventDefault();
    handleLogin(
      $("inputMssv").value,
      $("inputPassword").value,
      $("inputCookie").value,
      $("inputSsoUrl").value
    );
  };
  $("btnQuickDemo").onclick = () => handleLogin("52200123", "", "");

  let status = { mode: "sandbox", authenticated: false, profile: null, shifts: {}, days: {}, runner: null };
  try {
    status = await api("/api/status");
  } catch (err) {
    showToast("Đang kết nối lại máy chủ...", "warn");
  }
  state.mode = status.mode;
  state.authenticated = status.authenticated;
  state.profile = status.profile;
  state.shifts = status.shifts || {};
  state.days = status.days || {};

  renderPreferenceChips();
  renderAuthViews();
  renderRunnerState(status.runner);
  connectSSE();

  if (state.authenticated) {
    await refreshPortalData();
  }
  loadNews();

  // Wire remaining dashboard handlers
  $("btnRescanCourses").onclick = () =>
    withButtonLoading($("btnRescanCourses"), "⏳ Đang quét TDTU...", async () => {
      await refreshPortalData(true);
      showToast(`Đã quét lại ${state.courses.length} môn và ${state.registered.length} môn đã ĐK trực tiếp từ cổng!`, "success");
    });

  $("btnPresetCnsh").onclick = () => {
    state.selectedCourseCodes = new Set(["602021", "602024", "603062", "603146", "306102"]);
    renderCourses();
    showToast("Đã chọn nhanh 5 môn Công nghệ sinh học!", "success");
  };

  $("btnClearCourses").onclick = () => {
    state.selectedCourseCodes.clear();
    renderCourses();
    showToast("Đã bỏ chọn tất cả môn.", "info");
  };

  $("btnPresetMorning").onclick = () => {
    state.allowedShifts = new Set([1, 2]);
    state.preferredShifts = new Set([2]);
    renderPreferenceChips();
    showToast("Đã chọn chế độ chỉ học Buổi Sáng (Ca 1–2).", "info");
  };

  $("btnPresetAfternoon").onclick = () => {
    state.allowedShifts = new Set([3, 4]);
    state.preferredShifts = new Set([3]);
    renderPreferenceChips();
    showToast("Đã chọn chế độ chỉ học Buổi Chiều (Ca 3–4).", "info");
  };

  $("btnPresetAllShifts").onclick = () => {
    state.allowedShifts = new Set([1, 2, 3, 4]);
    state.preferredShifts = new Set([2, 3]);
    renderPreferenceChips();
    showToast("Đã mở lại Ca 1–Ca 4 (ưu tiên Ca 2–3).", "info");
  };

  $("btnLogout").onclick = async () => {
    stopRealtimeSync();
    await api("/api/logout", { method: "POST", body: "{}" });
    state.authenticated = false;
    state.profile = null;
    state.plans = [];
    state.studyPlan = [];
    state.courses = [];
    state.registered = [];
    renderAuthViews();
  };

  $("courseSearch").oninput = () => renderCourses();

  // TDTU Exact Live Registration Table handlers
  if ($("liveTableSearch")) {
    $("liveTableSearch").oninput = () => renderLiveTdtuTable();
  }
  if ($("chkHideFullRows")) {
    state.hideFullRows = $("chkHideFullRows").checked;
    $("chkHideFullRows").onchange = () => {
      state.hideFullRows = $("chkHideFullRows").checked;
      renderLiveTdtuTable();
      renderCourses();
    };
  }
  if ($("btnToggleRealtime")) {
    $("btnToggleRealtime").onclick = () => {
      state.realtimeEnabled = !state.realtimeEnabled;
      if (state.realtimeEnabled) {
        startRealtimeSync();
        showToast("🟢 Đã BẬT tự động cập nhật thời gian thực mỗi 10 giây!", "success");
      } else {
        stopRealtimeSync();
        showToast("⏸ Đã tạm dừng tự động quét thời gian thực.", "info");
      }
    };
  }
  const setLiveFilter = (mode) => {
    state.liveTableFilter = mode;
    for (const id of ["btnFilterAll", "btnFilterOpen", "btnFilterChecked"]) {
      const b = $(id);
      if (b) b.classList.toggle("active", b.dataset.liveFilter === mode);
    }
    renderLiveTdtuTable();
  };
  if ($("btnFilterAll")) $("btnFilterAll").onclick = () => setLiveFilter("all");
  if ($("btnFilterOpen")) $("btnFilterOpen").onclick = () => setLiveFilter("open");
  if ($("btnFilterChecked")) $("btnFilterChecked").onclick = () => setLiveFilter("checked");
  if ($("btnLiveTableRescan")) {
    $("btnLiveTableRescan").onclick = () =>
      withButtonLoading($("btnLiveTableRescan"), "⏳ Đang quét...", async () => {
        await refreshPortalData(true, true);
        showToast(`Đã quét mới ${state.courses.length} môn học từ cổng TDTU (${state.lastSyncedAt})!`, "success");
      });
  }
  if ($("btnLiveTableClearTicks")) {
    $("btnLiveTableClearTicks").onclick = () => {
      state.liveTickedSections.clear();
      renderLiveTdtuTable();
    };
  }
  if ($("btnLiveTableRegisterChecked")) {
    $("btnLiveTableRegisterChecked").onclick = () =>
      withButtonLoading($("btnLiveTableRegisterChecked"), "⏳ Quét toàn bộ & Tự động xác nhận...", async () => {
        const ids = [...state.liveTickedSections];
        if (!ids.length) {
          showToast("Hãy tick ít nhất 1 nhóm lớp trong bảng trước khi bấm Đăng ký!", "warn");
          return;
        }
        const t0 = performance.now();
        showLiveTableBanner(
          `⏳ Bước 1/2: Đang quét toàn bộ web TDTU, tự động tick điều khoản & gửi xác nhận ĐK ${ids.length} nhóm (${ids.join(", ")})...`,
          "warn"
        );
        const res = await api("/api/register-batch", {
          method: "POST",
          body: JSON.stringify({ section_ids: ids }),
        });
        const secElapsed = ((performance.now() - t0) / 1000).toFixed(1);
        if (res.needs_verification) {
          openVerifyModal(res.challenge || { section_id: ids[0], needs_captcha: true });
          showLiveTableBanner(`⚠️ Cổng TDTU yêu cầu nhập CAPTCHA để xác nhận (${secElapsed}s).`, "warn");
          return;
        }
        const okIds = res.registered || [];
        const failed = res.failed || [];
        for (const sid of okIds) {
          state.liveTickedSections.delete(sid);
        }
        await refreshPortalData(false);
        const parts = [
          ...okIds.map((s) => `✓ ${s}`),
          ...failed.map((f) => `✕ ${f.section_id}: ${f.message || "Chưa xác nhận"}`),
        ];
        const summary =
          failed.length === 0 && okIds.length > 0
            ? `✅ ĐĂNG KÝ & TỰ ĐỘNG XÁC NHẬN THÀNH CÔNG ${okIds.length}/${ids.length} nhóm (${secElapsed}s): ${parts.join(" • ")}`
            : `❌ KẾT QUẢ ĐK (${okIds.length}/${ids.length} thành công trong ${secElapsed}s): ${parts.join(" • ")}`;
        showLiveTableBanner(summary, failed.length === 0 && okIds.length > 0 ? "success" : okIds.length > 0 ? "warn" : "error");
        showToast(summary, okIds.length > 0 ? "success" : "warn");
      });
  }
  $("btnOptimize").onclick = () =>
    withButtonLoading($("btnOptimize"), "⏳ Đang tính lịch tối ưu...", async () => {
      const ok = await runOptimize();
      if (ok) showToast("Đã tìm thấy phương án lịch tối ưu!", "success");
      else showToast("Không tìm thấy phương án khớp — xem cảnh báo ở mục 3.", "warn");
    });
  $("btnOneClickAuto").onclick = () =>
    withButtonLoading($("btnOneClickAuto"), "⏳ Đang tìm & đăng ký...", async () => {
      const ok = await runOptimize();
      if (ok) await startAutoRegForActivePlan();
      else showToast("Không tìm thấy lịch phù hợp để đăng ký.", "warn");
    });
  $("btnAutoWatch").onclick = () =>
    withButtonLoading($("btnAutoWatch"), "⏳ Đang bật Auto-Watch...", async () => {
      const raw = ($("inputWatchCodes")?.value || "").trim();
      const typedCodes = raw
        ? raw.split(/[,;\s]+/).map((s) => s.trim().toUpperCase()).filter(Boolean)
        : [...state.selectedCourseCodes];
      if (!typedCodes.length) {
        showToast("Hãy nhập mã môn (vd: 306102, 602021) hoặc tích chọn môn trước!", "warn");
        return;
      }
      const runner = await api("/api/autoreg/watch", {
        method: "POST",
        body: JSON.stringify({
          course_codes: typedCodes,
          preferences: getPreferencesPayload(),
          auto_snipe: true,
          auto_logout_on_complete: $("chkAutoLogout") ? $("chkAutoLogout").checked : true,
          poll_interval: state.mode === "live" ? 3.0 : 0.2,
        }),
      });
      renderRunnerState(runner);
      showToast(`Đã bật Tự canh mở cổng (Auto-Watch) cho ${typedCodes.length} môn!`, "success");
    });
  $("btnStartAutoReg").onclick = () => startAutoRegForActivePlan();
  $("btnStopAutoReg").onclick = async () => {
    const runner = await api("/api/autoreg/stop", { method: "POST", body: "{}" });
    renderRunnerState(runner);
  };

  let sandboxCaptchaEnabled = Boolean(status.sandbox_captcha_enabled);
  const updateSandboxCaptchaBtn = () => {
    const b = $("btnToggleSandboxCaptcha");
    if (b) b.textContent = sandboxCaptchaEnabled ? "🧪 CAPTCHA Lab: ĐANG BẬT" : "🧪 CAPTCHA Lab: Tắt";
  };
  updateSandboxCaptchaBtn();

  $("btnToggleSandboxCaptcha").onclick = async () => {
    try {
      const res = await api("/api/sandbox/captcha-mode", {
        method: "POST",
        body: JSON.stringify({ enabled: !sandboxCaptchaEnabled }),
      });
      sandboxCaptchaEnabled = Boolean(res.enabled);
      updateSandboxCaptchaBtn();
      showToast(
        sandboxCaptchaEnabled
          ? "Đã BẬT thử thách CAPTCHA mô phỏng (Sandbox Lab)!"
          : "Đã TẮT thử thách CAPTCHA mô phỏng.",
        sandboxCaptchaEnabled ? "warn" : "info"
      );
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  $("btnSimDrop").onclick = async () => {
    const res = await api("/api/sandbox/simulate-drop", { method: "POST", body: "{}" });
    const count = res.freed?.length || 0;
    if (count > 0) {
      await refreshPortalData(false);
    } else {
      alert("Hiện tại không có lớp nào đang đầy để nhả chỗ.");
    }
  };

  $("btnResetSandbox").onclick = async () => {
    await api("/api/sandbox/reset", { method: "POST", body: "{}" });
    state.plans = [];
    await refreshPortalData();
  };

  $("btnDiagnose").onclick = async () => {
    const btn = $("btnDiagnose");
    btn.disabled = true;
    btn.textContent = "Đang chẩn đoán...";
    try {
      const diag = await api("/api/live/diagnose");
      const summary = (diag.checks || [])
        .map((c) => `${c.ok ? "✅" : "❌"} ${c.name}: ${c.detail}`)
        .join(" | ");
      const warn = $("planWarnings");
      warn.textContent = summary;
      warn.classList.remove("hidden");
      showToast(
        diag.ready
          ? "Hệ thống sẵn sàng 100% — cổng ĐKMH đang mở!"
          : diag.connected
          ? "Kết nối TDTU ổn định (cổng đang ngoài đợt ĐKMH)."
          : "Có mục kết nối chưa sẵn sàng, xem chi tiết ở bảng vàng.",
        diag.connected ? "success" : "warn"
      );
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "🩺 Chẩn đoán kết nối";
    }
  };

  $("btnCheckPortal").onclick = async () => {
    const btn = $("btnCheckPortal");
    btn.disabled = true;
    btn.textContent = "Đang kiểm tra cổng TDTU...";
    try {
      const res = await api("/api/live/check-portal", { method: "POST", body: "{}" });
      const warn = $("planWarnings");
      warn.textContent = res.message;
      warn.classList.remove("hidden");
      if (res.registration_open) {
        await refreshPortalData(false);
      }
    } catch (err) {
      alert(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Kiểm tra cổng ĐKMH & Lưu mẫu";
    }
  };

  $("btnRefreshNews").onclick = () =>
    withButtonLoading($("btnRefreshNews"), "⏳ Đang cập nhật...", () => loadNews(true));

  $("btnCancelVerify").onclick = () => {
    $("verifyModal").classList.add("hidden");
  };

  $("verifyForm").onsubmit = async (e) => {
    e.preventDefault();
    const captchaText = $("inputCaptcha").value.trim();
    const confirmPassword = $("inputConfirmPass").value;
    $("verifyModal").classList.add("hidden");
    $("inputCaptcha").value = "";
    $("inputConfirmPass").value = "";
    try {
      await api("/api/autoreg/verify", {
        method: "POST",
        body: JSON.stringify({
          captcha_text: captchaText,
          confirm_password: confirmPassword,
        }),
      });
      showToast("Đã gửi mã xác nhận — đang tiếp tục đăng ký!", "info");
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  $("btnOpenLiveConfig").onclick = () => openLiveConfigModal();
  $("btnCloseModal").onclick = () => $("liveConfigModal").classList.add("hidden");
  $("liveConfigForm").onsubmit = async (e) => {
    e.preventDefault();
    try {
      await api("/api/config/live", {
        method: "POST",
        body: JSON.stringify({
          base_url: $("cfgBaseUrl").value.trim(),
          dkmh_base_url: $("cfgDkmhUrl").value.trim(),
          login_path: $("cfgLoginPath").value.trim(),
          courses_path: $("cfgCoursesPath").value.trim(),
          register_path: $("cfgRegisterPath").value.trim(),
          min_retry_interval_seconds: parseFloat($("cfgRetryInterval").value) || 2.0,
        }),
      });
      $("liveConfigModal").classList.add("hidden");
      alert("Đã lưu cấu hình cổng TDTU Live thành công!");
    } catch (err) {
      alert(err.message);
    }
  };

  if (state.authenticated) {
    startRealtimeSync();
  }
}

init();
