let token = localStorage.token || "";
let currentTasks = [];
let myMissionsData = [];
let allClients = [];
let allTaskNames = [];
let showAllMissions = false;
let allTeamTasks = [];
let allTimeLogs = [];

// Timer State
let activeTask = null;
let timerInterval = null;
let activeStartTime = null;
let alerted50 = false;
let alerted80 = false;
let alerted100 = false;

// Admin state
let adminTeams = [];
let adminEmployees = [];
let adminClients = [];
let adminServices = [];
let adminIndustries = [];
let adminSections = [];
let adminModalContext = null;
let adminCurrentTab = null;

const beep = new Audio('data:audio/wav;base64,UklGRl9vT19XQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YV9vT18AAAA=');

async function api(url, opt = {}) {
  opt.headers = Object.assign(
    { "Content-Type": "application/json", "Authorization": "Bearer " + token },
    opt.headers || {}
  );

  const r = await fetch(url, opt);

  if (!r.ok) {
    const error = new Error(await r.text());
    error.status = r.status;
    throw error;
  }

  return r.json();
}
// --- HELPER: Check if user is Admin OR Managing Partner ---
function isGlobalViewer() {
  const role = who.textContent.toLowerCase();
  return role.includes("administrator") || role.includes("managing partner");
}

// ============================================================
// AUTH
// ============================================================

function setTenantHeading(tenant) {
  const element = document.getElementById("tenantName");
  if (element && tenant?.CompanyName) {
    element.textContent = tenant.CompanyName;
  }
}

function showCompanySelection(companies) {
  const login = document.getElementById("loginContainer");
  const app = document.getElementById("app");
  const selector = document.getElementById("companySelectionContainer");
  const select = document.getElementById("companySelect");
  const button = document.getElementById("selectCompanyButton");
  const error = document.getElementById("companySelectionError");

  if (!selector || !select || !button) {
    throw new Error("Company-selection interface is missing from the page.");
  }

  const list = Array.isArray(companies) ? companies : [];

  select.replaceChildren();

  const placeholder = document.createElement("option");
  placeholder.value = "";
  placeholder.textContent = "Choose a company...";
  select.appendChild(placeholder);

  list.forEach(company => {
    const option = document.createElement("option");
    option.value = String(company.CompanyID);

    const details = [
      company.CompanyCode,
      company.CompanyType,
      company.AccessRole
    ].filter(Boolean).join(" Â· ");

    const companyName = company.CompanyName || "Unnamed company";
    option.textContent = details
      ? `${companyName} (${details})`
      : companyName;

    select.appendChild(option);
  });

  select.disabled = list.length === 0;
  button.disabled = true;

  select.onchange = () => {
    button.disabled = !select.value;
  };

  if (error) {
    error.textContent = list.length
      ? ""
      : "No eligible working companies are available. Contact your administrator.";
    error.style.display = list.length ? "none" : "block";
  }

  if (login) login.style.display = "none";
  if (app) app.style.display = "none";
  selector.style.display = "block";
}

function showCompanySelectionError(message) {
  const error = document.getElementById("companySelectionError");

  if (error) {
    error.textContent = message || "Company selection failed. Please try again.";
    error.style.display = "block";
  }
}

async function openEmployeeApplication(user) {
  // Holding-only login has no operational company to select.
  // Enter its separately validated holding workspace directly.
  if (user && String(user.ContextType || "").toLowerCase() === "holding_admin") {
    await openHoldingDashboard(user);
    return;
  }
  const login = document.getElementById("loginContainer");
  const selector = document.getElementById("companySelectionContainer");
  const app = document.getElementById("app");

  const role = (user.Classification || "").toLowerCase();
  const hasAdminRights =
    role === "administrator" || role === "managing partner";

  who.textContent = user.EmployeeName +
    (user.Classification ? ` (${user.Classification})` : "");

  const adminButton = document.getElementById("btnAdminPanel");
  if (adminButton) {
    adminButton.style.display = hasAdminRights ? "inline-block" : "none";
  }

  const logsButton = document.getElementById("btnDownloadLogs");
  if (logsButton) {
    logsButton.style.display =
      (role === "team leader" || hasAdminRights) ? "inline-block" : "none";
  }

  const companyLabel = document.getElementById("activeCompanyLabel");
  if (companyLabel) {
    const name = user.ActiveCompanyName || "";
    const code = user.ActiveCompanyCode || "";

    companyLabel.textContent = code ? `${name} (${code})` : name;
    companyLabel.style.display = name ? "block" : "none";
  }

  if (login) login.style.display = "none";
  if (selector) selector.style.display = "none";
  if (app) app.style.display = "block";

  // A subsidiary is an operational context. Never leave the holding
  // workspace visible after switching out of it.
  holdingContext = null;
  const holdingDashboard = document.getElementById("holdingDashboard");
  if (holdingDashboard) holdingDashboard.style.display = "none";

  // Offer an explicit route back to holding administration only when
  // this employee has holding access in the current operational context.
  const holdingButton = document.getElementById("holdingAccessButton");
  if (holdingButton) {
    holdingButton.style.display = "none";
    try {
      const available = await api("/api/me/available-holdings");
      if ((available.holdings || []).length > 0) {
        holdingButton.style.display = "inline-block";
      }
    } catch (holdingAccessError) {
      console.warn("Could not load available holding access:", holdingAccessError);
    }
  }

  if ("Notification" in window && Notification.permission !== "granted") {
    Notification.requestPermission();
  }

  await checkActiveTimer();
  await loadMe();
}

async function doLogin(event) {
  if (event) event.preventDefault();

  try {
    const r = await api("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({
        username: u.value.trim(),
        password: p.value
      }),
    });

    token = r.token;
    localStorage.token = token;

    setTenantHeading(r.tenant);

    if (r.requires_company_selection) {
      showCompanySelection(r.companies || []);
      return;
    }

    // Resolve holding identity first: holding administrators have no
    // operational CompanyID and must not be sent through /api/me.
    try {
      const holdingUser = await api("/api/me/holding");
      await openHoldingDashboard(holdingUser);
      return;
    } catch (holdingError) {
      if (holdingError.status !== 403) throw holdingError;
    }

    const user = await api("/api/me");
    await openEmployeeApplication(user);

  } catch (e) {
    alert("Login failed: " + e.message);
  }
}

async function selectCompany() {
  const select = document.getElementById("companySelect");
  const button = document.getElementById("selectCompanyButton");

  if (!select || !button || !select.value) {
    showCompanySelectionError("Please choose a company before continuing.");
    return;
  }

  const companyId = Number(select.value);

  if (!Number.isInteger(companyId) || companyId <= 0) {
    showCompanySelectionError("The selected company is invalid.");
    return;
  }

  button.disabled = true;

  try {
    await api("/api/auth/select-company", {
      method: "POST",
      body: JSON.stringify({ company_id: companyId })
    });

    const user = await api("/api/me");
    await openEmployeeApplication(user);

  } catch (e) {
    showCompanySelectionError("Company selection failed: " + e.message);
    button.disabled = !select.value;
  }
}
async function doLogout() {
  if (activeTask) {
    alert("Please stop your active work session explicitly before logging out.");
    return;
  }

  try {
    await api("/api/auth/logout", { method: "POST" });
  } catch (e) {
    alert("Logout failed: " + e.message);
    return;
  }

  token = "";
  localStorage.removeItem("token");
  location.reload();
}

// ============================================================
// SHARED HELPERS
// ============================================================

function badge(s) {
  const m = { open: "#4caf50", not_started: "#9e9e9e", overdue: "#e53935" };
  return `<span style="background:${m[s]};color:#fff;padding:1px 6px;border-radius:4px;font-size:.8em">${s.replace('_', ' ')}</span>`;
}

function populateDropdown(id, defaultText, options) {
  const select = document.getElementById(id);
  if (select) {
    select.innerHTML = `<option value="all">${defaultText}</option>` +
      options.map(opt => `<option value="${String(opt).replace(/"/g, '&quot;')}">${opt}</option>`).join("");
  }
}

// ============================================================
// DOWNLOAD TIME LOGS
// ============================================================

async function downloadTimeLogs() {
  try {
    const r = await fetch("/api/admin/download-timelogs", {
      headers: { "Authorization": "Bearer " + token },
    });

    if (!r.ok) {
      const err = await r.json();
      throw Error(err.detail || "Failed to download file");
    }

    let filename = "TimeLogs.xlsx";
    const cd = r.headers.get("Content-Disposition") || "";
    const match = cd.match(/filename="([^"]+)"/);
    if (match) filename = match[1];

    const blob = await r.blob();
    const url = URL.createObjectURL(blob);

    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();

    setTimeout(() => {
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
    }, 100);
  } catch (e) {
    alert("Download failed: " + e.message);
  }
}

// ============================================================
// TIME LOGS
// ============================================================

async function showTimeLogs() {
  const dashboard = document.getElementById("homeDashboard");
if (dashboard) {
    dashboard.style.display = "none";
}

// Hide the other main application views.
[
    "listView",
    "missionView",
    "tableView",
    "teamTableView",
    "adminView",
    "allMissionsCard",
    "noWork"
].forEach(id => {
    const element = document.getElementById(id);
    if (element) {
        element.style.display = "none";
    }
});
  const hideIds = ["listView", "missionView", "tableView", "teamTableView", "adminView"];
  hideIds.forEach(id => {
    const el = document.getElementById(id);
    if (el) el.style.display = "none";
  });

  document.getElementById("timeLogsView").style.display = "block";
  window.scrollTo({ top: 0, behavior: "smooth" });

  const tbody = document.getElementById("timeLogsTableBody");
  tbody.innerHTML = `<tr><td colspan="7" style="text-align:center; padding: 2em;">Loading logs...</td></tr>`;

  try {
    const logs = await api("/api/admin/time-logs");
    allTimeLogs = logs;

    if (logs.length === 0) {
      tbody.innerHTML = `<tr><td colspan="7" style="text-align:center; padding: 2em;">No logs found.</td></tr>`;
      return;
    }

    const dates = [...new Set(logs.map(l => l.Date))].filter(Boolean).sort().reverse();
    const employees = [...new Set(logs.map(l => l.Employee))].filter(Boolean).sort();
    const tasks = [...new Set(logs.map(l => l.TaskName))].filter(Boolean).sort();

    populateDropdown("filterLogDate", "All Dates", dates);
    populateDropdown("filterLogEmployee", "All Employees", employees);
    populateDropdown("filterLogTask", "All Tasks", tasks);

    document.getElementById("filterLogStatus").value = "all";

    renderTimeLogs(logs);
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="7" style="text-align:center; padding: 2em; color: red;">Failed to load: ${e.message}</td></tr>`;
  }
}

function renderTimeLogs(logs) {
  const tbody = document.getElementById("timeLogsTableBody");
  if (logs.length === 0) {
    tbody.innerHTML = `<tr><td colspan="7" style="text-align:center; padding: 2em;">No logs match your filters.</td></tr>`;
    return;
  }
  tbody.innerHTML = logs.map(l => `
    <tr style="border-bottom: 1px solid #eee;">
      <td style="padding: 0.8em;">${l.Date || '-'}</td>
      <td style="padding: 0.8em;"><b>${l.Employee}</b></td>
      <td style="padding: 0.8em;">${l.TaskName || '-'}</td>
      <td style="padding: 0.8em;">${l.SignIn || '-'}</td>
      <td style="padding: 0.8em;">${l.SignOut || '-'}</td>
      <td style="padding: 0.8em;">${l.Hours || '0'}</td>
      <td style="padding: 0.8em;">${l.Description || '-'}</td>
    </tr>
  `).join("");
}

function filterLogs() {
  const dateF = document.getElementById("filterLogDate").value;
  const empF = document.getElementById("filterLogEmployee").value;
  const taskF = document.getElementById("filterLogTask").value;
  const statF = document.getElementById("filterLogStatus").value;

  const filtered = allTimeLogs.filter(l => {
    if (dateF !== "all" && l.Date !== dateF) return false;
    if (empF !== "all" && l.Employee !== empF) return false;
    if (taskF !== "all" && l.TaskName !== taskF) return false;
    if (statF !== "all" && l.Status !== statF) return false;
    return true;
  });

  renderTimeLogs(filtered);
}

function clearLogFilters() {
  document.getElementById("filterLogDate").value = "all";
  document.getElementById("filterLogEmployee").value = "all";
  document.getElementById("filterLogTask").value = "all";
  document.getElementById("filterLogStatus").value = "all";
  filterLogs();
}

function hideTimeLogs() {
    // Hide the Time Logs page.
    const timeLogsView = document.getElementById("timeLogsView");
    if (timeLogsView) {
        timeLogsView.style.display = "none";
    }

    // Return to the Management Dashboard.
    showHomeDashboard();
}

// ============================================================
// MISSIONS
// ============================================================

async function loadMe() {
  const isGlobal = isGlobalViewer();

  const sum = await api("/api/me/summary");

  if (!sum.HasWork) {
    document.getElementById("noWork").style.display = "block";
    document.getElementById("noWorkWho").textContent = sum.EmployeeName + " (" + sum.Username + ")";
    document.getElementById("myH").style.display = "none";
    document.getElementById("filterContainer").style.display = "none";
    document.getElementById("missions").innerHTML = "";
  } else {
    myMissionsData = await api("/api/me/missions");
    allClients = [...new Set(myMissionsData.map(m => m.CustomerName))].sort();
    setupClientDropdown();

    document.getElementById("filterContainer").style.display = "flex";
    filterMissions();
  }

  if (isGlobal) {
    await loadAllMissions();
    document.getElementById("myH").style.display = "none";
    document.getElementById("filterContainer").style.display = "none";
    document.getElementById("noWork").style.display = "none";
  } else {
    const card = document.getElementById("allMissionsCard");
    if (card) card.style.display = "none";
  }

  if (isGlobal) {
  showHomeDashboard();
} else {
  document.getElementById("listView").style.display = "block";
}
}

function toggleMissionView() {
  showAllMissions = !showAllMissions;
  const btn = document.getElementById("viewToggleBtn");
  btn.textContent = showAllMissions ? "Show Open Only" : "Show All Missions";
  btn.style.background = showAllMissions ? "#e53935" : "#4caf50";
  filterMissions();
}

async function showTableView() {
  document.getElementById("listView").style.display = "none";
  document.getElementById("tableView").style.display = "block";

  const tbody = document.getElementById("tableBody");
  tbody.innerHTML = "<tr><td colspan='8' style='padding: 1em; text-align: center;'>Loading tasks...</td></tr>";

  const query = document.getElementById("clientFilterInput").value.toLowerCase();
  const fiscalYear = document.getElementById("fiscalYearFilter").value.toLowerCase();
  const dateFrom = document.getElementById("missionDateFrom").value;
  const dateTo = document.getElementById("missionDateTo").value;

  const filtered = myMissionsData.filter(m => {
    const matchesClient = query === "" || m.CustomerName.toLowerCase().includes(query);
    const dbFY = m.FiscalYear ? String(m.FiscalYear).toLowerCase() : "";
    const matchesFiscal = fiscalYear === "" || dbFY.includes(fiscalYear);
    let matchesDate = true;
    if (dateFrom && m.WindowEnd < dateFrom) matchesDate = false;
    if (dateTo && m.WindowStart > dateTo) matchesDate = false;
    return matchesClient && matchesFiscal && matchesDate;
  });

  if (filtered.length === 0) {
    tbody.innerHTML = `<tr><td colspan="8" style="padding: 1em; text-align: center;">No missions found.</td></tr>`;
    return;
  }

  const allRows = [];
  for (const m of filtered) {
    try {
      const tasks = await api(`/api/me/missions/${m.MissionID}/team-tasks`);
      tasks.forEach(t => {
        const empName = t.EmployeeName || t.TeamMemberName || 'Unknown';
        allRows.push(`
          <tr style="border-bottom: 1px solid #eee;">
            <td style="padding: 0.8em; vertical-align: top;">
              <b>${m.CustomerName}</b><br>
              <span class="muted">ID ${m.IDHonorary}</span><br>
              <span class="muted" style="font-size: 0.85em;">FY: ${m.FiscalYear || '-'}</span>
            </td>
            <td style="padding: 0.8em; vertical-align: top; color: #FF0000; text-transform: uppercase; font-size: 0.85em;">${m.ServiceName || m.Service}</td>
            <td style="padding: 0.8em; vertical-align: top; font-size: 0.85em; font-weight: bold;">${empName}</td>
            <td style="padding: 0.8em; vertical-align: top;">${m.WindowStart} Ã¢â€ â€™ ${m.WindowEnd}<br>${badge(m.WindowStatus)}</td>
            <td style="padding: 0.8em; vertical-align: top; font-size: 0.85em; color: #555;">${t.TaskDescription || "-"}</td>
            <td style="padding: 0.8em; vertical-align: top; font-weight: bold;">${t.TaskName}</td>
            <td style="padding: 0.8em; vertical-align: top;">${t.AllocatedHours} h</td>
            <td style="padding: 0.8em; vertical-align: top;">${t.Accomplished ? 'Ã¢Å“â€¦ Done' : 'Ã¢ÂÂ³ Pending'}</td>
          </tr>
        `);
      });
    } catch (err) { console.error(err); }
  }
  tbody.innerHTML = allRows.join("") || `<tr><td colspan="8" style="padding: 1em; text-align: center;">No tasks found.</td></tr>`;
}

function hideTableView() {
  document.getElementById("listView").style.display = "block";
  document.getElementById("tableView").style.display = "none";
}

function setupClientDropdown() {
  const input = document.getElementById("clientFilterInput");
  const list = document.getElementById("clientFilterList");
  input.addEventListener("focus", () => showClientOptions(input.value));
  input.addEventListener("click", () => showClientOptions(input.value));
  input.addEventListener("input", (e) => showClientOptions(e.target.value));
  document.addEventListener("click", (e) => {
    if (!e.target.closest('.searchable-dropdown')) list.style.display = "none";
  });
}

function showClientOptions(query) {
  const list = document.getElementById("clientFilterList");
  const q = query.toLowerCase();
  const filtered = allClients.filter(c => c.toLowerCase().includes(q));
  let html = `<div class="dropdown-item" onclick="selectClient('All Clients')" style="font-weight: bold;">All Clients</div>`;
  if (filtered.length === 0 && q !== "all clients") {
    html += `<div style="padding: 8px 12px; color: #888;">No matching clients</div>`;
  } else {
    html += filtered.map(c => `<div class="dropdown-item" onclick="selectClient('${c.replace(/'/g, "\\'")}')">${c}</div>`).join("");
  }
  list.innerHTML = html;
  list.style.display = "block";
}

function selectClient(clientName) {
  const input = document.getElementById("clientFilterInput");
  input.value = clientName === "All Clients" ? "" : clientName;
  document.getElementById("clientFilterList").style.display = "none";
  filterMissions();
}

function filterMissions() {
  const query = document.getElementById("clientFilterInput").value.toLowerCase();
  const fiscalYear = document.getElementById("fiscalYearFilter").value.toLowerCase();
  const dateFrom = document.getElementById("missionDateFrom").value;
  const dateTo = document.getElementById("missionDateTo").value;

  const filtered = myMissionsData.filter(m => {
    if (!showAllMissions && m.WindowStatus === "overdue") return false;
    const matchesClient = query === "" || m.CustomerName.toLowerCase().includes(query);
    const dbFY = m.FiscalYear ? String(m.FiscalYear).toLowerCase() : "";
    const matchesFiscal = fiscalYear === "" || dbFY.includes(fiscalYear);
    let matchesDate = true;
    if (dateFrom && m.WindowEnd < dateFrom) matchesDate = false;
    if (dateTo && m.WindowStart > dateTo) matchesDate = false;
    return matchesClient && matchesFiscal && matchesDate;
  });

  if (filtered.length === 0) {
    document.getElementById("missions").innerHTML = `<p class="muted">No missions found.</p>`;
    return;
  }

  document.getElementById("missions").innerHTML = filtered.map(m => {
    const isReadOnly = m.WindowStatus === "overdue";
    return `
    <div class="card">
      <div class="row">
        <div>
          <b>${m.CustomerName}</b> <span class="muted">(ID ${m.IDHonorary})</span><br>
          <span class="muted" style="font-size: 0.85em; text-transform: uppercase; color: #FF0000">${m.ServiceName || m.Service}</span>
          ${m.FiscalYear ? `<span class="muted" style="font-size: 0.85em; margin-left: 10px; font-weight: bold;">FY: ${m.FiscalYear}</span>` : ""}
        </div>
        ${badge(m.WindowStatus)}
        <span class="muted">${m.WindowStart} Ã¢â€ â€™ ${m.WindowEnd}</span>
      </div>
      <div class="muted">${m.DaysRemaining} days remaining Ã‚Â· ${m.TasksTotal} tasks</div>
      <div style="margin:.5em 0">Hours
        <div class="bar">
          <div class="fill ${m.PctConsumed > 100 ? 'warn' : ''}" style="width:${Math.min(m.PctConsumed || 0, 100)}%"></div>
        </div>
        <span class="muted">${m.ConsumedHours.toFixed(1)} / ${m.AllocatedHours.toFixed(1)} h (${m.PctConsumed || 0}%)</span>
      </div>
      <div>Tasks done: ${m.TasksDone} / ${m.TasksTotal}</div>
      ${!isReadOnly ? `<button onclick="pick(${m.MissionID})">Open mission</button>` : `<div style="margin-top: 0.5em; color: #888; font-size: 0.85em; font-style: italic;">(Read-only: Mission is overdue)</div>`}
    </div>`;
  }).join("");
}

// ============================================================
// TASK DROPDOWN / FILTER
// ============================================================

function setupTaskDropdown() {
  const input = document.getElementById("taskSearch");
  const list = document.getElementById("taskSearchList");
  if (!input || !list) return;
  input.addEventListener("focus", () => showTaskOptions(input.value));
  input.addEventListener("click", () => showTaskOptions(input.value));
  input.addEventListener("input", (e) => { showTaskOptions(e.target.value); filterTasks(); });
  document.addEventListener("click", (e) => {
    if (!e.target.closest('.searchable-dropdown')) list.style.display = "none";
  });
}

function showTaskOptions(query) {
  const list = document.getElementById("taskSearchList");
  const q = query.toLowerCase();
  const filtered = allTaskNames.filter(t => t.toLowerCase().includes(q));
  let html = `<div class="dropdown-item" onclick="selectTask('')" style="font-weight: bold;">Show All Tasks</div>`;
  if (filtered.length === 0 && q !== "") {
    html += `<div style="padding: 8px 12px; color: #888;">No matching tasks</div>`;
  } else {
    html += filtered.slice(0, 50).map(t => `<div class="dropdown-item" onclick="selectTask('${t.replace(/'/g, "\\'")}')">${t}</div>`).join("");
  }
  list.innerHTML = html;
  list.style.display = "block";
}

function selectTask(taskName) {
  document.getElementById("taskSearch").value = taskName;
  document.getElementById("taskSearchList").style.display = "none";
  filterTasks();
}

function filterTasks() {
  const query = document.getElementById("taskSearch").value.toLowerCase();
  const dateFrom = document.getElementById("taskDateFrom").value;
  const dateTo = document.getElementById("taskDateTo").value;
  const filtered = currentTasks.filter(t => {
    const taskName = (t.TaskName || "").toLowerCase();
    const taskDesc = (t.TaskDescription || "").toLowerCase();
    const matchesText = taskName.includes(query) || taskDesc.includes(query);
    let matchesDate = true;
    if (dateFrom && t.Date2 && t.Date2 < dateFrom) matchesDate = false;
    if (dateTo && t.Date1 && t.Date1 > dateTo) matchesDate = false;
    return matchesText && matchesDate;
  });
  renderTasks(filtered);
}

// ============================================================
// ALL MISSIONS
// ============================================================

async function loadAllMissions() {
  if (!isGlobalViewer()) return;
  try {
    const ms = await api("/api/admin/missions");
    if (!ms.length) return;
    const el = document.getElementById("allMissions");
    if (el) {
      el.innerHTML = ms.map(m => `
        <div class="card">
          <div class="row">
            <div>
              <b>${m.CustomerName}</b> <span class="muted">(ID ${m.IDHonorary})</span><br>
              <span class="muted" style="font-size: 0.85em; text-transform: uppercase; color: #FF0000;">${m.ServiceName || m.Service}</span>
              ${m.FiscalYear ? `<span class="muted" style="font-size: 0.85em; margin-left: 10px; font-weight: bold;">FY: ${m.FiscalYear}</span>` : ""}
            </div>
            ${badge(m.WindowStatus)}
            <span class="muted">${m.WindowStart} Ã¢â€ â€™ ${m.WindowEnd}</span>
            <span class="muted">Ã‚Â· ${m.TasksTotal} tasks Ã‚Â· ${m.AllocatedHours} h</span>
          </div>

        </div>`).join("");
    }
    const card = document.getElementById("allMissionsCard");
    if (card) card.style.display = "block";
  } catch (e) { console.error("loadAllMissions:", e); }
}

async function exportMission(missionId, customerName) {
  try {
    const r = await fetch(`/api/admin/export/${missionId}`, { headers: { "Authorization": "Bearer " + token } });
    if (!r.ok) throw Error(await r.text());
    const blob = await r.blob();
    let filename = `${customerName}_${missionId}_mission.xlsx`;
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
  } catch (e) { alert("Export failed: " + e.message); }
}

// ============================================================
// OPEN MISSION / TASKS
// ============================================================

async function pick(mid) {
  const hideIds = ["myH", "filterContainer", "listView", "allMissionsCard", "adminView", "noWork"];
  hideIds.forEach(id => {
    const el = document.getElementById(id);
    if (el) el.style.display = "none";
  });

  const missionView = document.getElementById("missionView");
  if (missionView) missionView.style.display = "block";

  const btnIds = ["btnViewLogs", "btnDownloadLogs", "btnAdminPanel"];
  btnIds.forEach(id => {
    const el = document.getElementById(id);
    if (el) el.style.display = "none";
  });

  if (document.getElementById("taskSearch")) document.getElementById("taskSearch").value = "";
  if (document.getElementById("taskSearchList")) document.getElementById("taskSearchList").style.display = "none";
  if (document.getElementById("taskDateFrom")) document.getElementById("taskDateFrom").value = "";
  if (document.getElementById("taskDateTo")) document.getElementById("taskDateTo").value = "";

  const userRole = who.textContent.toLowerCase();
  const btnTeamTasks = document.getElementById("btnViewTeamTasks");
  if (btnTeamTasks) {
    if (userRole.includes("team leader") || userRole.includes("administrator") || userRole.includes("managing partner")) {
      btnTeamTasks.style.display = "inline-block";
    } else {
      btnTeamTasks.style.display = "none";
    }
  }

  currentTasks = await api(`/api/me/missions/${mid}/tasks`);
  const taskNamesSet = new Set();
  currentTasks.forEach(t => {
    if (t.TaskName) taskNamesSet.add(t.TaskName);
    if (t.TaskDescription) taskNamesSet.add(t.TaskDescription);
  });
  allTaskNames = Array.from(taskNamesSet).sort();
  setupTaskDropdown();
  renderTasks(currentTasks);
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function renderTasks(tasks) {
  const container = document.getElementById("taskList");
  const activeTasks = tasks.filter(t => !t.Accomplished);
  if (activeTasks.length === 0) {
    container.innerHTML = `<p class="muted">No active tasks found.</p>`;
    return;
  }
  container.innerHTML = activeTasks.map(t => `
    <div class="card" style="${activeTask && activeTask.TaskID === t.TaskID ? 'border-color: #2b6cb0; border-width: 2px;' : ''}">
      <div class="muted">${t.TaskDescription || ""}</div>
      <b>${t.TaskName}</b><br>
      Allocated: ${t.AllocatedHours} h
      ${t.Signindate ? `<br><span class="muted">Sign in ${t.Signindate} ${t.Signintime || ""}${t.Signoutdate ? ` Ã‚Â· out ${t.Signoutdate} ${t.Signouttime || ""}` : " Ã‚Â· still open"}</span>` : ""}
      <div style="margin-top: 0.5em;">
        ${activeTask && activeTask.TaskID === t.TaskID
          ? `<button onclick="stopTimer()" style="background:#e53935;">Stop Timer</button>`
          : `<button onclick='startTask(${JSON.stringify(t).replace(/'/g, "&#39;")})'>Start timer</button>`}
        <label style="margin-left: 1em;"><input type="checkbox" onchange="confirmAccomplished(${t.TaskID}, this)"> Accomplished</label>
      </div>
    </div>`).join("");
}

async function confirmAccomplished(tid, checkbox) {
  if (checkbox.checked) {
    if (confirm("Are you sure this task is fully accomplished?")) await upd(tid, 'Accomplished', true);
    else checkbox.checked = false;
  }
}

async function upd(tid, field, value) {
  await api("/api/tasks/" + tid, { method: "PATCH", body: JSON.stringify({ [field]: value }) });
  if (field === "Accomplished" && value === true) {
    currentTasks = currentTasks.map(t => t.TaskID === tid ? { ...t, Accomplished: true } : t);
    renderTasks(currentTasks);
  }
}

// ============================================================
// TIMER
// ============================================================

async function checkActiveTimer() {
  try {
    const res = await api("/api/tasks/active");

    if (!res.active) return;

    activeTask = res;

    const startTimeObj = new Date(
      res.LoginTime.endsWith("Z")
        ? res.LoginTime
        : res.LoginTime + "Z"
    );

    const elapsedMs = Date.now() - startTimeObj.getTime();
    activeStartTime = Date.now() - elapsedMs;

    alerted50 = false;
    alerted80 = false;
    alerted100 = false;

    const bar = document.getElementById("activeTimerBar");
    bar.style.display = "block";
    bar.className = "card";

    document.getElementById("timerTaskName").textContent =
      res.SessionType === "mission"
        ? res.TaskName
        : res.TaskName;

    document.getElementById("timerAlert").style.display = "none";

    if (timerInterval) clearInterval(timerInterval);

    tickTimer();
    timerInterval = setInterval(tickTimer, 1000);

  } catch (e) {
    console.error("Failed to check active timer:", e);
  }
}

async function startTask(task) {
  if (activeTask) {
    alert("You already have an active work session. Stop it explicitly before starting another.");
    return;
  }

  try {
    await api(`/api/tasks/${task.TaskID}/start`, { method: "POST" });
  } catch (e) {
    alert("Could not start task: " + e.message);
    return;
  }

  try {
    const res = await api("/api/tasks/active");

    if (res.active) {
      activeTask = res;
    } else {
      activeTask = {
        ...task,
        SessionType: "task",
        PreviousHours: 0
      };
    }
  } catch (e) {
    activeTask = {
      ...task,
      SessionType: "task",
      PreviousHours: 0
    };
  }

  activeStartTime = Date.now();

  if (activeTask.LoginTime) {
    const startTimeObj = new Date(
      activeTask.LoginTime.endsWith("Z")
        ? activeTask.LoginTime
        : activeTask.LoginTime + "Z"
    );

    if (!Number.isNaN(startTimeObj.getTime())) {
      activeStartTime = Date.now() -
        (Date.now() - startTimeObj.getTime());
    }
  }

  alerted50 = false;
  alerted80 = false;
  alerted100 = false;

  const bar = document.getElementById("activeTimerBar");
  bar.style.display = "block";
  bar.className = "card";

  document.getElementById("timerTaskName").textContent =
    activeTask.TaskName;

  document.getElementById("timerAlert").style.display = "none";

  renderTasks(currentTasks);

  if (timerInterval) clearInterval(timerInterval);

  tickTimer();
  timerInterval = setInterval(tickTimer, 1000);
}

async function stopTimer() {
  if (!activeTask) return;

  const sessionToStop = activeTask;

  const jobDesc = prompt(
    "Please enter a brief description of the work you completed:"
  );

  if (jobDesc === null) return;

  const isMissionSession =
    sessionToStop.SessionType === "mission";

  let stopError = null;

  try {
    if (isMissionSession) {
      await api(
        `/api/me/missions/${sessionToStop.MissionID}/stop`,
        {
          method: "POST",
          body: JSON.stringify({ JobDesc: jobDesc })
        }
      );
    } else {
      await api(
        `/api/tasks/${sessionToStop.TaskID}/stop`,
        {
          method: "POST",
          body: JSON.stringify({ JobDesc: jobDesc })
        }
      );
    }
  } catch (error) {
    stopError = error;

    try {
      const serverState = await api("/api/tasks/active");

      if (
        serverState.active &&
        serverState.SessionID === sessionToStop.SessionID
      ) {
        alert(
          "The work session could not be stopped. " +
          "It is still active. " + error.message
        );
        return;
      }

      if (serverState.active) {
        alert(
          "The server reports a different active work session. " +
          "Refresh the page to synchronize the timer."
        );
        return;
      }

    } catch (checkError) {
      alert(
        "The stop result could not be verified. " +
        "Your timer has been left running. " +
        error.message
      );
      return;
    }
  }

  clearInterval(timerInterval);
  timerInterval = null;

  activeTask = null;
  activeStartTime = null;

  document.getElementById("activeTimerBar").style.display = "none";

  if (stopError) {
    alert(
      "The work session is no longer active, but the stop request " +
      "reported an error: " + stopError.message
    );
  }

  if (currentTasks.length > 0) {
    try {
      const mid = currentTasks[0].MissionID;
      currentTasks = await api(`/api/me/missions/${mid}/tasks`);
      renderTasks(currentTasks);
    } catch (error) {
      console.error(
        "Work session stopped, but task list refresh failed:",
        error
      );
      alert(
        "The work session was stopped, but the task list could not be refreshed."
      );
    }
  }
}

function formatTime(ms) {
  const totalSeconds = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(totalSeconds / 3600).toString().padStart(2, '0');
  const m = Math.floor((totalSeconds % 3600) / 60).toString().padStart(2, '0');
  const s = (totalSeconds % 60).toString().padStart(2, '0');
  return `${h}:${m}:${s}`;
}

function tickTimer() {
  if (!activeStartTime || !activeTask) return;

  const elapsedMs = Date.now() - activeStartTime;

  const bar = document.getElementById("activeTimerBar");
  const alertDiv = document.getElementById("timerAlert");

  // Mission-level sessions track elapsed time only.
  if (activeTask.SessionType === "mission") {
    document.getElementById("timerDisplay").textContent =
      formatTime(elapsedMs);

    bar.classList.remove("timer-warning");
    bar.classList.remove("timer-overtime");

    alertDiv.style.display = "none";
    return;
  }

  // Preserve the existing allocated-time countdown for tasks.
  const previousMs =
    (activeTask.PreviousHours || 0) * 3600 * 1000;

  const allocatedMs =
    (activeTask.AllocatedHours * 3600 * 1000) - previousMs;

  const remainingMs = allocatedMs - elapsedMs;

  const totalAllocatedMs =
    activeTask.AllocatedHours * 3600 * 1000;

  const pct = totalAllocatedMs > 0
    ? ((elapsedMs + previousMs) / totalAllocatedMs)
    : 0;

  if (remainingMs > 0) {
    document.getElementById("timerDisplay").textContent =
      formatTime(remainingMs);
  } else {
    document.getElementById("timerDisplay").textContent =
      "+" + formatTime(Math.abs(remainingMs));
  }

  if (pct >= 0.5 && !alerted50) {
    alerted50 = true;
    triggerAlert(
      "50% of allocated time reached",
      "You have half of the allocated time remaining for this task."
    );
  }

  if (pct >= 0.8 && !alerted80) {
    alerted80 = true;
    bar.classList.add("timer-warning");
    triggerAlert(
      "80% of allocated time reached",
      "You have 20% of the allocated time left for this task."
    );
  }

  if (pct >= 1.0 && !alerted100) {
    alerted100 = true;
    triggerAlert(
      "Time limit reached!",
      "You have exceeded the allocated time for this task. Overtime is being tracked."
    );
  }

  if (pct >= 1.0) {
    bar.classList.add("timer-overtime");
    alertDiv.style.display = "block";
    alertDiv.innerHTML =
      `<b>OVERTIME:</b> You are ${formatTime(Math.abs(remainingMs))} past the allocated duration.`;
  } else {
    bar.classList.remove("timer-overtime");
    alertDiv.style.display = "none";
  }
}

function triggerAlert(title, body) {
  beep.play().catch(() => {});
  if ("Notification" in window && Notification.permission === "granted") new Notification(title, { body });
  else alert(`${title}\n\n${body}`);
}

// ============================================================
// NAVIGATION
// ============================================================

function goBack() {
  document.getElementById("missionView").style.display = "none";
  document.getElementById("myH").style.display = "block";
  document.getElementById("filterContainer").style.display = "flex";
  document.getElementById("listView").style.display = "block";
  document.getElementById("allMissionsCard").style.display = "block";
  document.getElementById("btnViewLogs").style.display = "inline-block";
  const role = who.textContent.toLowerCase();
  const hasAdminRights = role.includes("administrator") || role.includes("managing partner");
  if (role.includes("team leader") || hasAdminRights) document.getElementById("btnDownloadLogs").style.display = "inline-block";
  document.getElementById("btnAdminPanel").style.display = hasAdminRights ? "inline-block" : "none";
  document.getElementById("timeLogsView").style.display = "none";
  document.getElementById("teamTableView").style.display = "none";
  window.scrollTo({ top: 0, behavior: "smooth" });
}

// ============================================================
// TEAM TASKS TABLE
// ============================================================

async function showTeamTable() {
  const mid = currentTasks[0].MissionID;
  document.getElementById("missionView").style.display = "none";
  document.getElementById("teamTableView").style.display = "block";
  const tbody = document.getElementById("teamTableBody");
  tbody.innerHTML = "<tr><td colspan='5' style='padding: 1em; text-align: center;'>Loading tasks...</td></tr>";
  try {
    const tasks = await api(`/api/me/missions/${mid}/team-tasks`);
    allTeamTasks = tasks;
    const employees = [...new Set(tasks.map(t => t.EmployeeName || t.TeamMemberName || 'Unknown'))].sort();
    const sections = [...new Set(tasks.map(t => t.TaskDescription || '-'))].filter(Boolean).sort();
    const taskNames = [...new Set(tasks.map(t => t.TaskName || '-'))].filter(Boolean).sort();
    populateDropdown("filterTeamEmployee", "All Employees", employees);
    populateDropdown("filterTeamSection", "All Sections", sections);
    populateDropdown("filterTeamTaskName", "All Tasks", taskNames);
    document.getElementById("filterTeamStatus").value = "all";
    renderTeamTasks(tasks);
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="5" style="padding: 1em; text-align: center; color: red;">Failed to load tasks: ${err.message}</td></tr>`;
  }
}

function renderTeamTasks(tasks) {
  const tbody = document.getElementById("teamTableBody");
  if (tasks.length === 0) {
    tbody.innerHTML = `<tr><td colspan="5" style="padding: 1em; text-align: center;">No tasks match your filters.</td></tr>`;
    return;
  }
  tbody.innerHTML = tasks.map(t => {
    const empName = t.EmployeeName || t.TeamMemberName || 'Unknown';
    return `
      <tr style="border-bottom: 1px solid #eee;">
        <td style="padding: 0.8em; vertical-align: top; font-size: 0.85em; font-weight: bold;">${empName}</td>
        <td style="padding: 0.8em; vertical-align: top; font-size: 0.85em; color: #555;">${t.TaskDescription || "-"}</td>
        <td style="padding: 0.8em; vertical-align: top; font-weight: bold;">${t.TaskName}</td>
        <td style="padding: 0.8em; vertical-align: top;">${t.AllocatedHours} h</td>
        <td style="padding: 0.8em; vertical-align: top;">${t.Accomplished ? 'Ã¢Å“â€¦ Done' : 'Ã¢ÂÂ³ Pending'}</td>
      </tr>`;
  }).join("");
}

function filterTeamTasks() {
  const empFilter = document.getElementById("filterTeamEmployee").value;
  const sectionFilter = document.getElementById("filterTeamSection").value;
  const taskFilter = document.getElementById("filterTeamTaskName").value;
  const statusFilter = document.getElementById("filterTeamStatus").value;
  const filtered = allTeamTasks.filter(t => {
    const empName = t.EmployeeName || t.TeamMemberName || 'Unknown';
    const taskDesc = t.TaskDescription || '-';
    const taskName = t.TaskName || '-';
    if (empFilter !== "all" && empName !== empFilter) return false;
    if (sectionFilter !== "all" && taskDesc !== sectionFilter) return false;
    if (taskFilter !== "all" && taskName !== taskFilter) return false;
    if (statusFilter === 'done' && !t.Accomplished) return false;
    if (statusFilter === 'pending' && t.Accomplished) return false;
    return true;
  });
  renderTeamTasks(filtered);
}

function clearTeamFilters() {
  document.getElementById("filterTeamEmployee").value = "all";
  document.getElementById("filterTeamSection").value = "all";
  document.getElementById("filterTeamTaskName").value = "all";
  document.getElementById("filterTeamStatus").value = "all";
  filterTeamTasks();
}

function hideTeamTable() {
  document.getElementById("teamTableView").style.display = "none";
  document.getElementById("missionView").style.display = "block";
}
function showHomeDashboard() {
    hideMainViews();

    // Explicitly hide the Administration panel and its contents.
    const adminView = document.getElementById("adminView");
    if (adminView) {
        adminView.style.display = "none";
    }

    // Hide the mission and time-log views.
    const missionView = document.getElementById("missionView");
    if (missionView) missionView.style.display = "none";

    const timeLogsView = document.getElementById("timeLogsView");
    if (timeLogsView) timeLogsView.style.display = "none";

    // Display the management dashboard.
    const dashboard = document.getElementById("homeDashboard");
    if (dashboard) {
        dashboard.style.display = "block";
    }

    // Reset the administration tab selection.
    adminCurrentTab = null;
}

function openMissionWorkspace() {
  document.getElementById("homeDashboard").style.display = "none";

  document.getElementById("adminView").style.display = "none";
  document.getElementById("timeLogsView").style.display = "none";

  document.getElementById("listView").style.display = "block";

  if (isGlobalViewer()) {
    document.getElementById("myH").style.display = "none";
    document.getElementById("filterContainer").style.display = "none";
    document.getElementById("allMissionsCard").style.display = "block";
  }

  window.scrollTo({ top: 0, behavior: "smooth" });
}

function openAdminSection(tab) {
  showAdminPanel(tab);
}
// ============================================================
// ADMIN PANEL
// ============================================================

function showAdminPanel(tab = "teams") {

  const hideIds = [
    "homeDashboard",
    "listView",
    "missionView",
    "tableView",
    "teamTableView",
    "timeLogsView",
    "allMissionsCard",
    "noWork",
    "myH",
    "filterContainer"
  ];

  hideIds.forEach(id => {
    const el = document.getElementById(id);
    if (el) el.style.display = "none";
  });

  document.getElementById("adminView").style.display = "block";

  // Select the requested administration section.
  showAdminTab(tab);

  window.scrollTo({ top: 0, behavior: "smooth" });
}

function hideAdminPanel() {
  document.getElementById("adminView").style.display = "none";

  if (isGlobalViewer()) {
    showHomeDashboard();
  } else {
    document.getElementById("listView").style.display = "block";
  }

  window.scrollTo({ top: 0, behavior: "smooth" });
}

function showAdminTab(tab) {
  adminCurrentTab = tab;

  const tabs = [
    "teams",
    "employees",
    "clients",
    "services",
    "industries",
    "sections" // NEW
  ];

  tabs.forEach(t => {
    const el = document.getElementById(
      "adminTab" + t[0].toUpperCase() + t.slice(1)
    );

    if (el) {
      el.style.display = (t === tab) ? "block" : "none";
    }

    const btn = document.getElementById(
      "tabBtn" + t[0].toUpperCase() + t.slice(1)
    );

    if (btn) {
      btn.style.background = (t === tab) ? "#1a4f82" : "#2b6cb0";
    }
  });

  if (tab === "teams") loadAdminTeams();
  if (tab === "employees") loadAdminEmployees();
  if (tab === "clients") loadAdminClients();
  if (tab === "services") loadAdminServices();
  if (tab === "industries") loadAdminIndustries();
  if (tab === "sections") loadAdminSections(); // NEW
}

// ---------- TEAMS ----------

async function loadAdminTeams() {
  const tbody = document.getElementById("adminTeamsBody");
  tbody.innerHTML = `<tr><td colspan="4" style="text-align:center; padding:1em;">Loading...</td></tr>`;
  try {
    adminTeams = await api("/api/admin/teams");
    tbody.innerHTML = adminTeams.map(t => `
      <tr style="border-bottom: 1px solid #eee;">
        <td style="padding:.6em;"><b>${t.TeamName}</b></td>
        <td style="padding:.6em;">${t.LeaderName || '<i>none</i>'}</td>
        <td style="padding:.6em;">${t.MemberCount ?? '-'}</td>
        <td style="padding:.6em;">
          <button onclick="openTeamForm(${t.LeaderID})">Edit</button>
          <button onclick="deleteTeam(${t.LeaderID})" style="background:#e53935;">Delete</button>
        </td>
      </tr>`).join("") || `<tr><td colspan="4" style="text-align:center; padding:1em;">No teams.</td></tr>`;
  } catch (e) { tbody.innerHTML = `<tr><td colspan="4" style="color:red; padding:1em;">${e.message}</td></tr>`; }
}

async function openTeamForm(leaderId = null) {
  const editing = leaderId != null;
  const team = editing ? adminTeams.find(t => t.LeaderID === leaderId) : {};
  const emps = await api("/api/admin/employees");
  adminEmployees = emps;
  const empOptions = emps.map(e => `<option value="${e.EmployeeID}" ${team.LeaderID === e.EmployeeID ? "selected" : ""}>${e.EmployeeName} (${e.Username})</option>`).join("");
  const memberIds = team.member_ids || [];
  const memberChecks = emps.map(e => `<label style="display:block;"><input type="checkbox" class="teamMemberChk" value="${e.EmployeeID}" ${memberIds.includes(e.EmployeeID) ? "checked" : ""}/> ${e.EmployeeName}</label>`).join("");
  document.getElementById("adminModalTitle").textContent = editing ? "Edit Team" : "New Team";
  document.getElementById("adminModalFields").innerHTML = `
    <label style="display:block; margin-bottom:.5em;">Team Name<input id="tmName" value="${team.TeamName || ''}" style="width:100%"></label>
    <label style="display:block; margin-bottom:.5em;">Leader<select id="tmLeader" style="width:100%"><option value="">Ã¢â‚¬â€ none Ã¢â‚¬â€</option>${empOptions}</select></label>
    <div style="margin-top:.5em;"><b>Members</b><div style="max-height:200px; overflow:auto; border:1px solid #ddd; padding:.4em; border-radius:4px;">${memberChecks}</div></div>`;
  adminModalContext = { type: "team", mode: editing ? "edit" : "create", id: leaderId };
  document.getElementById("adminModal").style.display = "block";
}

async function deleteTeam(leaderId) {
  if (!confirm("Detach all members from this team?")) return;
  try {
    await api(`/api/admin/teams/${leaderId}`, { method: "DELETE" });
    loadAdminTeams();
  } catch (e) { alert("Delete failed: " + e.message); }
}

// ---------- EMPLOYEES ----------

async function loadAdminEmployees() {
  const tbody = document.getElementById("adminEmployeesBody");
  tbody.innerHTML = `<tr><td colspan="5" style="text-align:center; padding:1em;">Loading...</td></tr>`;
  try {
    adminEmployees = await api("/api/admin/employees");
    tbody.innerHTML = adminEmployees.map(e => `
      <tr style="border-bottom: 1px solid #eee;">
        <td style="padding:.6em;"><b>${e.EmployeeName}</b></td>
        <td style="padding:.6em;">${e.Username}</td>
        <td style="padding:.6em;">${e.Classification || '-'}</td>
        <td style="padding:.6em;">${e.TeamLeader || '<i>none</i>'}</td>
        <td style="padding:.6em;">
          <button onclick="openEmployeeForm(${e.EmployeeID})">Edit</button>
          <button onclick="deleteEmployee(${e.EmployeeID})" style="background:#e53935;">Delete</button>
        </td>
      </tr>`).join("") || `<tr><td colspan="5" style="text-align:center; padding:1em;">No employees.</td></tr>`;
  } catch (e) { tbody.innerHTML = `<tr><td colspan="5" style="color:red; padding:1em;">${e.message}</td></tr>`; }
}

async function openEmployeeForm(empId = null) {
  const editing = empId != null;
  const emp = editing ? adminEmployees.find(e => e.EmployeeID === empId) : {};
  const teams = adminTeams.length ? adminTeams : await api("/api/admin/teams");
  adminTeams = teams;
  const leaderOptions = teams.filter(t => !editing || t.LeaderID !== empId).map(t => `<option value="${t.LeaderName}" ${emp.TeamLeader === t.LeaderName ? "selected" : ""}>${t.LeaderName}</option>`).join("");
  document.getElementById("adminModalTitle").textContent = editing ? "Edit Employee" : "New Employee";
  document.getElementById("adminModalFields").innerHTML = `
    <label style="display:block; margin-bottom:.5em;">Name<input id="empName" value="${emp.EmployeeName || ''}" style="width:100%"></label>
    <label style="display:block; margin-bottom:.5em;">Username<input id="empUser" value="${emp.Username || ''}" style="width:100%" ${editing ? "readonly" : ""}></label>
    <label style="display:block; margin-bottom:.5em;">Password<input id="empPass" type="password" placeholder="${editing ? "(leave blank to keep)" : ""}" style="width:100%"></label>
    <label style="display:block; margin-bottom:.5em;">Classification<select id="empClass" style="width:100%">${["Member", "Team Leader", "Administrator", "Managing Partner"].map(c => `<option ${emp.Classification === c ? "selected" : ""}>${c}</option>`).join("")}</select></label>
    <label style="display:block; margin-bottom:.5em;">Reports to (Team Leader)<select id="empTeam" style="width:100%"><option value="">Ã¢â‚¬â€ none Ã¢â‚¬â€</option>${leaderOptions}</select></label>`;
  adminModalContext = { type: "employee", mode: editing ? "edit" : "create", id: empId };
  document.getElementById("adminModal").style.display = "block";
}

async function deleteEmployee(empId) {
  if (!confirm("Delete this employee?")) return;
  try {
    await api(`/api/admin/employees/${empId}`, { method: "DELETE" });
    loadAdminEmployees();
  } catch (e) { alert("Delete failed: " + e.message); }
}

// ---------- CLIENTS ----------

async function loadAdminClients() {
  const tbody = document.getElementById("adminClientsBody");
  tbody.innerHTML = `<tr><td colspan="8" style="text-align:center; padding:1em;">Loading...</td></tr>`;
  try {
    adminClients = await api("/api/admin/clients");
    tbody.innerHTML = adminClients.map(c => `
      <tr style="border-bottom: 1px solid #eee;">
        <td style="padding:.6em;"><b>${c.CustomerName}</b></td>
        <td style="padding:.6em;">
          ${c.IndustryName 
            ? `<span title="${c.IndustryGroup || ''}">${c.IndustryGroup ? c.IndustryGroup + ' — ' : ''}${c.IndustryName}</span>` 
            : '<i>—</i>'}
        </td>
        <td style="padding:.6em;">${c.ClientType || '-'}</td>
        <td style="padding:.6em;">${c.IDHonorary || '-'}</td>
        <td style="padding:.6em;">${c.Phone || '-'}</td>
        <td style="padding:.6em;">${c.City || '-'}</td>
        <td style="padding:.6em;">${c.TeamLeader || '-'}</td>
        <td style="padding:.6em;">
          ${c.ClientID != null ? `
            <button onclick="openClientForm(${c.ClientID})">Edit</button>
            <button onclick="deleteClient(${c.ClientID})" style="background:#e53935;">Delete</button>
          ` : `<span class="muted" style="font-size:.85em; font-style:italic;">from missions</span>`}
        </td>
      </tr>`).join("") || `<tr><td colspan="8" style="text-align:center; padding:1em;">No clients.</td></tr>`;
  } catch (e) { tbody.innerHTML = `<tr><td colspan="8" style="color:red; padding:1em;">${e.message}</td></tr>`; }
}

async function openClientForm(clientId = null) {
  const editing = clientId != null;
  const c = editing ? adminClients.find(x => x.ClientID === clientId) : {};

  if (!adminIndustries.length) {
    try { adminIndustries = await api("/api/admin/industries"); } catch (e) {}
  }
  const sorted = [...adminIndustries].sort((a, b) =>
    (a.ClientType || '').localeCompare(b.ClientType || '') ||
    (a.Industry || '').localeCompare(b.Industry || '')
  );
  const industryOptions = sorted.map(i =>
    `<option value="${i.Industry}">${i.ClientType} Ã¢â‚¬â€ ${i.Industry}</option>`
  ).join("");

  const isFallback = (c.IndustryName || '').toLowerCase() === 'unclassified';
  const prefill = isFallback ? '' : (c.IndustryName || '');

  document.getElementById("adminModalTitle").textContent = editing ? "Edit Client" : "New Client";
  document.getElementById("adminModalFields").innerHTML = `
    <label style="display:block; margin-bottom:.5em;">Customer Name
      <input id="clName" value="${c.CustomerName || ''}" style="width:100%">
    </label>

    <label style="display:block; margin-bottom:.5em;">Industry
      <input id="clIndustry" list="clIndustryList" value="${prefill}"
             placeholder="Type to search (e.g. Bank, Hospital, Trading)"
             style="width:100%">
      <datalist id="clIndustryList">${industryOptions}</datalist>
    </label>

    <div style="display:grid; grid-template-columns:1fr 1fr; gap:.5em;">
      <label>Client Type
        <input id="clType" value="${c.ClientType || ''}" style="width:100%">
      </label>
      <label>ID Honorary
        <input id="clID" value="${c.IDHonorary || ''}" style="width:100%">
      </label>
      <label>Phone 1
        <input id="clPhone" value="${c.Phone || ''}" style="width:100%">
      </label>
      <label>Phone 2
        <input id="clPhone2" value="${c.Phone2 || ''}" style="width:100%">
      </label>
      <label>Email
        <input id="clEmail" value="${c.Email || ''}" style="width:100%">
      </label>
      <label>Contact
        <input id="clContact" value="${c.Contact || ''}" style="width:100%">
      </label>
      <label>Country
        <input id="clCountry" value="${c.Country || ''}" style="width:100%">
      </label>
      <label>Nationality
        <input id="clNationality" value="${c.Nationality || ''}" style="width:100%">
      </label>
      <label>Region
        <input id="clRegion" value="${c.Region || ''}" style="width:100%">
      </label>
      <label>City
        <input id="clCity" value="${c.City || ''}" style="width:100%">
      </label>
      <label>Street
        <input id="clStreet" value="${c.Street || ''}" style="width:100%">
      </label>
      <label>Building
        <input id="clBuilding" value="${c.Building || ''}" style="width:100%">
      </label>
    </div>

    <label style="display:block; margin-top:.5em; margin-bottom:.5em;">Address
      <input id="clAddr" value="${c.Address || ''}" style="width:100%">
    </label>

    <label style="display:block; margin-bottom:.5em;">Team Leader
      <input id="clTeamLeader" value="${c.TeamLeader || ''}" style="width:100%">
    </label>

    <p class="muted" style="font-size:.85em;">
      ${isFallback 
        ? 'Currently <b>Unclassified</b>. Pick a real industry from the list, or type a new one Ã¢â‚¬â€ it will be created automatically.'
        : 'If the Industry you type doesn\'t exist, it will be created automatically.'}
    </p>
  `;
  adminModalContext = { type: "client", mode: editing ? "edit" : "create", id: clientId };
  document.getElementById("adminModal").style.display = "block";
}

async function deleteClient(clientId) {
  if (!confirm("Delete this client?")) return;
  try {
    await api(`/api/admin/clients/${clientId}`, { method: "DELETE" });
    loadAdminClients();
  } catch (e) { alert("Delete failed: " + e.message); }
}

// ---------- SERVICES ----------

async function loadAdminServices() {
  const tbody = document.getElementById("adminServicesBody");
  tbody.innerHTML = `<tr><td colspan="3" style="text-align:center; padding:1em;">Loading...</td></tr>`;
  try {
    adminServices = await api("/api/admin/services");
    tbody.innerHTML = adminServices.map(s => {
      const letter = (s.Letter || "").replace(/\s+/g, " ").trim();
      const preview = letter.length > 80 ? letter.slice(0, 80) + "Ã¢â‚¬Â¦" : (letter || "Ã¢â‚¬â€");
      return `
        <tr style="border-bottom: 1px solid #eee;">
          <td style="padding:.6em;"><b>${s.ServiceName}</b></td>
          <td style="padding:.6em; color:#555; font-size:.9em;">${preview}</td>
          <td style="padding:.6em;">
            <button onclick="openServiceForm(${s.ServiceID})">Edit</button>
            <button onclick="deleteService(${s.ServiceID})" style="background:#e53935;">Delete</button>
          </td>
        </tr>`;
    }).join("") || `<tr><td colspan="3" style="text-align:center; padding:1em;">No services.</td></tr>`;
  } catch (e) { tbody.innerHTML = `<tr><td colspan="3" style="color:red; padding:1em;">${e.message}</td></tr>`; }
}

function openServiceForm(serviceId = null) {
  const editing = serviceId != null;
  const s = editing ? adminServices.find(x => x.ServiceID === serviceId) : {};
  document.getElementById("adminModalTitle").textContent = editing ? "Edit Service" : "New Service";
  document.getElementById("adminModalFields").innerHTML = `
    <label style="display:block; margin-bottom:.5em;">Service Name
      <input id="svcName" value="${(s.ServiceName || '').replace(/"/g,'&quot;')}" style="width:100%">
    </label>
    <label style="display:block; margin-bottom:.5em;">Engagement Letter
      <textarea id="svcLetter" rows="12" style="width:100%; font-family: monospace; font-size:.9em; padding:.4em;">${s.Letter || ''}</textarea>
    </label>
    <p class="muted" style="font-size:.85em;">Multi-line text preserved. Accompanies the contract with the client.</p>`;
  adminModalContext = { type: "service", mode: editing ? "edit" : "create", id: serviceId };
  document.getElementById("adminModal").style.display = "block";
}

async function deleteService(serviceId) {
  if (!confirm("Delete this service? This cannot be undone.")) return;
  try {
    await api(`/api/admin/services/${serviceId}`, { method: "DELETE" });
    loadAdminServices();
  } catch (e) { alert("Delete failed: " + e.message); }
}

// ---------- INDUSTRIES ----------

async function loadAdminIndustries() {
  const tbody = document.getElementById("adminIndustriesBody");
  tbody.innerHTML = `<tr><td colspan="3" style="text-align:center; padding:1em;">Loading...</td></tr>`;
  try {
    adminIndustries = await api("/api/admin/industries");
    tbody.innerHTML = adminIndustries.map(i => `
      <tr style="border-bottom: 1px solid #eee;">
        <td style="padding:.6em; color:#555;">${i.ClientType || 'Ã¢â‚¬â€'}</td>
        <td style="padding:.6em;"><b>${i.Industry}</b></td>
        <td style="padding:.6em;">
          <button onclick="openIndustryForm(${i.IndustryID})">Edit</button>
          <button onclick="deleteIndustry(${i.IndustryID})" style="background:#e53935;">Delete</button>
        </td>
      </tr>`).join("") || `<tr><td colspan="3" style="text-align:center; padding:1em;">No industries.</td></tr>`;
  } catch (e) { tbody.innerHTML = `<tr><td colspan="3" style="color:red; padding:1em;">${e.message}</td></tr>`; }
}

function openIndustryForm(industryId = null) {
  const editing = industryId != null;
  const i = editing ? adminIndustries.find(x => x.IndustryID === industryId) : {};
  const clientTypes = [...new Set(adminIndustries.map(x => x.ClientType).filter(Boolean))].sort();
  const typeOptions = clientTypes.map(t => `<option value="${t.replace(/"/g,'&quot;')}"></option>`).join("");
  document.getElementById("adminModalTitle").textContent = editing ? "Edit Industry" : "New Industry";
  document.getElementById("adminModalFields").innerHTML = `
    <label style="display:block; margin-bottom:.5em;">Industry Group
      <input id="indType" list="indTypeList" value="${(i.ClientType || '').replace(/"/g,'&quot;')}" style="width:100%">
      <datalist id="indTypeList">${typeOptions}</datalist>
    </label>
    <label style="display:block; margin-bottom:.5em;">Industry Name
      <input id="indName" value="${(i.Industry || '').replace(/"/g,'&quot;')}" style="width:100%">
    </label>
    <p class="muted" style="font-size:.85em;">New Client Types get created automatically on save.</p>`;
  adminModalContext = { type: "industry", mode: editing ? "edit" : "create", id: industryId };
  document.getElementById("adminModal").style.display = "block";
}

async function deleteIndustry(industryId) {
  if (!confirm("Delete this industry?")) return;
  try {
    await api(`/api/admin/industries/${industryId}`, { method: "DELETE" });
    loadAdminIndustries();
  } catch (e) { alert("Delete failed: " + e.message); }
}
function sectionEscape(value) {
    if (value === null || value === undefined) {
        return "";
    }

    return String(value)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#039;");
}
async function loadAdminSections() {
  const tbody = document.getElementById("adminSectionsBody");
  if (!tbody) return;

  tbody.innerHTML = `
    <tr>
      <td colspan="8" style="text-align:center;padding:1em;">
        Loading Section Catalog...
      </td>
    </tr>`;

  try {
    adminSections = await api("/api/admin/sections");

    const industrySelect =
      document.getElementById("sectionFilterIndustry");

    const serviceSelect =
      document.getElementById("sectionFilterService");

    const oldIndustry = industrySelect?.value || "all";
    const oldService = serviceSelect?.value || "all";

    const industries = [
      ...new Set(adminSections.map(x => x.Industry).filter(Boolean))
    ].sort((a, b) => a.localeCompare(b));

    const services = [
      ...new Set(adminSections.map(x => x.Service).filter(Boolean))
    ].sort((a, b) => a.localeCompare(b));

    if (industrySelect) {
      industrySelect.innerHTML =
        `<option value="all">All Industries</option>` +
        industries.map(v =>
          `<option value="${sectionEscape(v)}">${sectionEscape(v)}</option>`
        ).join("");
    }

    if (serviceSelect) {
      serviceSelect.innerHTML =
        `<option value="all">All Services</option>` +
        services.map(v =>
          `<option value="${sectionEscape(v)}">${sectionEscape(v)}</option>`
        ).join("");
    }

    if (industrySelect && industries.includes(oldIndustry)) {
      industrySelect.value = oldIndustry;
    }

    if (serviceSelect && services.includes(oldService)) {
      serviceSelect.value = oldService;
    }

    renderAdminSections();

  } catch (e) {
    console.error("Failed to load Section Catalog:", e);

    tbody.innerHTML = `
      <tr>
        <td colspan="8" style="color:#c00;padding:1em;">
          Failed to load Section Catalog: ${sectionEscape(e.message)}
        </td>
      </tr>`;
  }
}
function renderAdminSections() {
  const tbody = document.getElementById("adminSectionsBody");
  if (!tbody) return;

  const industry =
    document.getElementById("sectionFilterIndustry")?.value || "all";

  const service =
    document.getElementById("sectionFilterService")?.value || "all";

  const q = (
    document.getElementById("sectionSearchInput")?.value || ""
  ).trim().toLowerCase();

  const rows = adminSections.filter(x => {
    if (industry !== "all" && x.Industry !== industry) return false;
    if (service !== "all" && x.Service !== service) return false;

    if (q && ![
      x.Industry,
      x.Service,
      x.SectionName,
      x.SubSectionName,
      x.SubSubSectionName,
      x.Remarks
    ].some(v => String(v ?? "").toLowerCase().includes(q))) {
      return false;
    }

    return true;
  });

  tbody.innerHTML = rows.map(x => `
    <tr style="border-bottom:1px solid #eee;">
      <td>${sectionEscape(x.Industry)}</td>
      <td>${sectionEscape(x.Service)}</td>
      <td>${sectionEscape(x.SectionName || "Ã¢â‚¬â€")}</td>
      <td>${sectionEscape(x.SubSectionName || "Ã¢â‚¬â€")}</td>
      <td>${sectionEscape(x.SubSubSectionName || "Ã¢â‚¬â€")}</td>
      <td style="text-align:right;">
        ${Number(x.DefaultHours ?? 1).toFixed(2)}
      </td>
      <td>${sectionEscape(x.Remarks || "")}</td>
      <td>
        <button onclick="openSectionForm(${Number(x.SectionID)})">
          Edit
        </button>
        <button
          onclick="deleteSection(${Number(x.SectionID)})"
          style="background:#e53935;">
          Delete
        </button>
      </td>
    </tr>
  `).join("") || `
    <tr>
      <td colspan="8" style="text-align:center;padding:1em;">
        No Section Catalog records match your filters.
      </td>
    </tr>`;

  const count = document.getElementById("sectionCatalogCount");

  if (count) {
    count.textContent = `${rows.length} of ${adminSections.length} records`;
  }
}
function openSectionForm(sectionId = null) {
  const editing = sectionId != null;

  const s = editing
    ? adminSections.find(
        x => Number(x.SectionID) === Number(sectionId)
      )
    : {};

  if (editing && !s) {
    alert("Section Catalog record not found. Refresh the list and try again.");
    return;
  }

  const field = (id, label, value, required = false, type = "text") => `
    <label style="display:block;margin-bottom:.65em;">
      ${label}${required ? " *" : ""}
      <input
        id="${id}"
        type="${type}"
        ${required ? "required" : ""}
        value="${sectionEscape(value ?? "")}"
        style="width:100%;box-sizing:border-box;padding:.55em;">
    </label>`;

  document.getElementById("adminModalTitle").textContent =
    editing ? "Edit Section Catalog Record" : "New Section Catalog Record";

  document.getElementById("adminModalFields").innerHTML =
    field("secIndustry", "Industry", s.Industry, true) +
    field("secService", "Service", s.Service, true) +
    field("secSection", "Section", s.SectionName) +
    field("secSubSection", "Subsection", s.SubSectionName) +
    field("secSubSubSection", "Sub-subsection", s.SubSubSectionName) +
    field("secDefaultHours", "Default Hours", s.DefaultHours ?? 1, true, "number") +
    `<label style="display:block;margin-bottom:.65em;">
      Remarks
      <textarea id="secRemarks" rows="3"
        style="width:100%;box-sizing:border-box;padding:.55em;">${sectionEscape(s.Remarks || "")}</textarea>
    </label>
    <p class="muted" style="font-size:.85em;">
      Industry and Service are required. Enter at least one Section,
      Subsection, or Sub-subsection.
    </p>`;

  document.getElementById("secDefaultHours").min = "0";
  document.getElementById("secDefaultHours").step = "0.25";

  adminModalContext = {
    type: "section",
    mode: editing ? "edit" : "create",
    id: sectionId
  };

  document.getElementById("adminModal").style.display = "block";
}
async function deleteSection(sectionId) {
  const section = adminSections.find(
    x => Number(x.SectionID) === Number(sectionId)
  );

  const label = section
    ? [
        section.SectionName,
        section.SubSectionName,
        section.SubSubSectionName
      ].filter(Boolean).join(" / ")
    : "this record";

  if (!confirm(
    `Delete ${label || "this Section Catalog record"}? It will be hidden but retained in the database.`
  )) return;

  try {
    await api(`/api/admin/sections/${sectionId}`, {
      method: "DELETE"
    });

    await loadAdminSections();

  } catch (e) {
    alert("Delete failed: " + e.message);
  }
}
// ---------- MODAL SUBMIT ----------

async function submitAdminModal() {
  const ctx = adminModalContext;
  if (!ctx) return;
  const isEdit = ctx.mode === "edit";
  const url = {
    team:     "/api/admin/teams"      + (isEdit ? `/${ctx.id}` : ""),
    employee: "/api/admin/employees"  + (isEdit ? `/${ctx.id}` : ""),
    client:   "/api/admin/clients"    + (isEdit ? `/${ctx.id}` : ""),
    service:  "/api/admin/services"   + (isEdit ? `/${ctx.id}` : ""),
    industry: "/api/admin/industries" + (isEdit ? `/${ctx.id}` : ""),
    section:  "/api/admin/sections"   + (isEdit ? `/${ctx.id}` : ""), // NEW

  }[ctx.type];
  const method = isEdit ? "PATCH" : "POST";

  let payload = {};
  try {
    if (ctx.type === "team") {
      payload = {
        TeamName: document.getElementById("tmName").value.trim(),
        LeaderEmployeeID: Number(document.getElementById("tmLeader").value) || null,
        MemberIDs: [...document.querySelectorAll(".teamMemberChk:checked")].map(c => Number(c.value)),
      };
    } else if (ctx.type === "employee") {
      payload = {
        EmployeeName: document.getElementById("empName").value.trim(),
        Username: document.getElementById("empUser").value.trim(),
        Password: document.getElementById("empPass").value || undefined,
        Classification: document.getElementById("empClass").value,
        TeamLeader: document.getElementById("empTeam").value || null,
      };
      if (isEdit && !payload.Password) delete payload.Password;
    }  else if (ctx.type === "client") {
  const typedRaw = (document.getElementById("clIndustry").value || "").trim();
  const typed = typedRaw.toLowerCase();
  let industryId = null;

  if (typed) {
    let match = adminIndustries.find(i => (i.Industry || '').toLowerCase() === typed);
    if (!match && typed.length >= 3) {
      match = adminIndustries.find(i =>
        (i.Industry || '').toLowerCase().startsWith(typed) &&
        (i.Industry || '').toLowerCase() !== 'unclassified'
      );
    }
    if (!match) {
      try {
        const created = await api("/api/admin/industries", {
          method: "POST",
          body: JSON.stringify({ ClientType: "Other", Industry: typedRaw }),
        });
        industryId = created.IndustryID;
        adminIndustries = await api("/api/admin/industries");
      } catch (err) {
        alert("Could not create industry: " + err.message);
        return;
      }
    } else {
      industryId = match.IndustryID;
    }
  }

  payload = {
    CustomerName: document.getElementById("clName").value.trim(),
    IDHonorary:   document.getElementById("clID").value.trim() || null,
    Contact:      document.getElementById("clContact").value.trim() || null,
    Email:        document.getElementById("clEmail").value.trim() || null,
    Phone:        document.getElementById("clPhone").value.trim() || null,
    Phone2:       document.getElementById("clPhone2").value.trim() || null,
    Address:      document.getElementById("clAddr").value.trim() || null,
    Building:     document.getElementById("clBuilding").value.trim() || null,
    Street:       document.getElementById("clStreet").value.trim() || null,
    City:         document.getElementById("clCity").value.trim() || null,
    Region:       document.getElementById("clRegion").value.trim() || null,
    Country:      document.getElementById("clCountry").value.trim() || null,
    Nationality:  document.getElementById("clNationality").value.trim() || null,
    ClientType:   document.getElementById("clType").value.trim() || null,
    TeamLeader:   document.getElementById("clTeamLeader").value.trim() || null,
    IndustryID:   industryId,
  };
    } else if (ctx.type === "service") {
      payload = {
        ServiceName: document.getElementById("svcName").value.trim(),
        Letter: document.getElementById("svcLetter").value,
      };
    } else if (ctx.type === "industry") {
      payload = {
        ClientType: document.getElementById("indType").value.trim(),
        Industry: document.getElementById("indName").value.trim(),
      };
    } else if (ctx.type === "section") {
      payload = {};
    }

    await api(url, { method, body: JSON.stringify(payload) });
    closeAdminModal();

    if (ctx.type === "team") loadAdminTeams();
    if (ctx.type === "employee") loadAdminEmployees();
    if (ctx.type === "client") loadAdminClients();
    if (ctx.type === "service") loadAdminServices();
    if (ctx.type === "industry") loadAdminIndustries();
  } catch (e) { alert("Save failed: " + e.message); }
}

function closeAdminModal() {
  document.getElementById("adminModal").style.display = "none";
  document.getElementById("adminModalFields").innerHTML = "";
  adminModalContext = null;
}


// ============================================================
// HOLDING ADMINISTRATION WORKSPACE
// ============================================================

let holdingContext = null;
let holdingOverview = { subsidiaries: [], employees: [], clients: [] };
let holdingSelectedEmployeeId = null;
let holdingEditingEmployeeId = null;

let holdingCurrentEmployeeId = null;
let holdingEditingSubsidiaryId = null;
let holdingEditingClientId = null;

function holdingEscape(value) {
  return String(value ?? "").replace(/[&<>"']/g, ch => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[ch]);
}

function holdingMessage(message, isError = false) {
  const element = document.getElementById("holdingMessage");
  if (!element) return;
  element.textContent = message;
  element.className = "holding-message" + (isError ? " error" : "");
  element.style.display = "block";
}

function hideHoldingForms() {
  ["holdingSubsidiaryEditPanel", "holdingClientEditPanel"].forEach(id => {
    const panel = document.getElementById(id);
    if (panel) panel.style.display = "none";
  });

  [
    "holdingSubsidiaryForm",
    "holdingEmployeeForm",
    "holdingEmployeeEditPanel",
    "holdingClientForm"
  ].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.style.display = "none";
  });
  holdingEditingEmployeeId = null;
}

function showHoldingForm(type) {
  hideHoldingForms();
  const el = document.getElementById(
    type === "subsidiary" ? "holdingSubsidiaryForm" :
    type === "employee" ? "holdingEmployeeForm" : "holdingClientForm"
  );
  if (el) el.style.display = "block";
  if (type === "employee") renderHoldingCompanyChoices();
}

function showHoldingTab(tab) {
  ["subsidiaries", "employees", "clients"].forEach(name => {
    const panel = document.getElementById("holdingTab" +
      name.charAt(0).toUpperCase() + name.slice(1));
    if (panel) panel.style.display = name === tab ? "block" : "none";
  });
  document.querySelectorAll(".holding-tab").forEach(button => {
    button.classList.toggle("active",
      button.textContent.toLowerCase().includes(
        tab === "clients" ? "shared" : tab
      ));
  });
  hideHoldingForms();
}

async function showHoldingOptions() {
  try {
    // If this operational session came from a holding dashboard, return
    // to that exact holding instead of trying to enter it a second time.
    try {
      await api("/api/auth/return-to-holding", { method: "POST" });
      const user = await api("/api/me/holding");
      await openHoldingDashboard(user);
      return;
    } catch (returnError) {
      // A standalone operational session has no originating holding.
      // Only that expected context conflict should use the selection flow.
      if (returnError.status !== 409) throw returnError;
    }

    const result = await api("/api/me/available-holdings");
    const holdings = result.holdings || [];
    if (!holdings.length) {
      alert("No holding-administration access is available for this account.");
      return;
    }

    let selectedId;
    if (holdings.length === 1) {
      selectedId = Number(holdings[0].CompanyID);
    } else {
      const choices = holdings.map((h, i) =>
        `${i + 1}. ${h.CompanyName} (${h.CompanyCode})`
      ).join("\n");
      const answer = prompt(
        "Choose a holding by entering its number:\n" + choices
      );
      const index = Number(answer) - 1;
      if (!Number.isInteger(index) || index < 0 || index >= holdings.length) return;
      selectedId = Number(holdings[index].CompanyID);
    }

    await api("/api/auth/enter-holding", {
      method: "POST",
      body: JSON.stringify({ holding_company_id: selectedId })
    });
    const user = await api("/api/me/holding");
    await openHoldingDashboard(user);
  } catch (e) {
    alert("Could not enter holding administration: " + e.message);
  }
}


async function openHoldingDashboard(user) {
  holdingCurrentEmployeeId = Number(user.EmployeeID);
  holdingContext = user;
  holdingSelectedEmployeeId = null;

  const login = document.getElementById("loginContainer");
  const selector = document.getElementById("companySelectionContainer");
  const app = document.getElementById("app");
  if (login) login.style.display = "none";
  if (selector) selector.style.display = "none";
  if (app) app.style.display = "block";

  setTenantHeading({ CompanyName: user.HoldingCompanyName });
  const whoEl = document.getElementById("who");
  if (whoEl) {
    whoEl.textContent = `${user.EmployeeName} (${user.HoldingCompanyRole})`;
  }

  const companyLabel = document.getElementById("activeCompanyLabel");
  if (companyLabel) {
    companyLabel.textContent =
      `${user.HoldingCompanyName} (${user.HoldingCompanyCode}) Â· Holding administration`;
    companyLabel.style.display = "block";
  }

  const holdingButton = document.getElementById("holdingAccessButton");
  if (holdingButton) holdingButton.style.display = "none";

  const logsButton = document.getElementById("btnDownloadLogs");
  if (logsButton) logsButton.style.display = "none";

  const timer = document.getElementById("activeTimerBar");
  if (timer) timer.style.display = "none";

  if (typeof hideMainViews === "function") hideMainViews();
  const dashboard = document.getElementById("holdingDashboard");
  if (dashboard) dashboard.style.display = "block";

  const title = document.getElementById("holdingTitle");
  if (title) title.textContent = user.HoldingCompanyName + " Â· Holding administration";

  await loadHoldingOverview();
}

async function enterHoldingSubsidiary(companyId) {
  try {
    await api("/api/auth/enter-subsidiary", {
      method: "POST",
      body: JSON.stringify({ company_id: Number(companyId) })
    });
    const user = await api("/api/me");
    await openEmployeeApplication(user);
  } catch (e) {
    alert("Could not open subsidiary: " + e.message);
  }
}

async function loadHoldingOverview() {
  const [overview, employeeResult] = await Promise.all([
    api("/api/holding-admin/overview"),
    api("/api/holding-admin/employees")
  ]);
  holdingOverview = {
    subsidiaries: overview.subsidiaries || [],
    employees: employeeResult.employees || [],
    clients: overview.clients || []
  };
  renderHoldingSubsidiaries();
  renderHoldingEmployees();
  renderHoldingClients();
}


function renderHoldingSubsidiaries() {
  const el = document.getElementById("holdingSubsidiariesList");
  if (!el) return;
  if (!holdingOverview.subsidiaries.length) {
    el.innerHTML = '<p class="muted">No subsidiaries have been created yet.</p>';
    return;
  }
  el.innerHTML = `<table class="holding-table">
    <thead><tr><th>Company</th><th>Code</th><th>Status</th><th>Actions</th></tr></thead>
    <tbody>${holdingOverview.subsidiaries.map(s => {
      const id = Number(s.CompanyID);
      const active = Number(s.IsActive) === 1;
      return `<tr>
        <td>${holdingEscape(s.CompanyName)}</td>
        <td>${holdingEscape(s.CompanyCode)}</td>
        <td>${active ? "Active" : "Inactive"}</td>
        <td>
          ${active ? `<button type="button" class="holding-small"
            onclick="enterHoldingSubsidiary(${id})">Open subsidiary</button>` : ""}
          <button type="button" class="holding-small"
            onclick="showHoldingSubsidiaryEditPanel(${id})">Edit</button>
          <button type="button" class="holding-small"
            onclick="runHoldingLifecycle('subsidiary',${id},${active ? 1 : 0})">
            ${active ? "Deactivate / Delete" : "Reactivate / Delete"}</button>
        </td>
      </tr>`;
    }).join("")}</tbody></table>`;
}

function renderHoldingCompanyChoices() {
  const el = document.getElementById("holdingEmployeeCompanyChoices");
  if (!el) return;
  el.innerHTML = holdingOverview.subsidiaries.filter(s => Number(s.IsActive) === 1)
    .map(s => `<label class="holding-check">
      <input type="checkbox" name="holdingEmployeeCompany"
             value="${Number(s.CompanyID)}">
      ${holdingEscape(s.CompanyName)} (${holdingEscape(s.CompanyCode)})
    </label>`).join("") || '<p class="muted">Create an active subsidiary first.</p>';
}


function renderHoldingEmployees() {
  const el = document.getElementById("holdingEmployeesList");
  if (!el) return;
  if (!holdingOverview.employees.length) {
    el.innerHTML = '<p class="muted">No holding employees found.</p>';
    return;
  }
  const activeSubs = holdingOverview.subsidiaries.filter(s => Number(s.IsActive) === 1);
  el.innerHTML = `<table class="holding-table">
    <thead><tr><th>Employee</th><th>Username</th><th>Status</th><th>Subsidiary access</th><th>Actions</th></tr></thead>
    <tbody>${holdingOverview.employees.map(e => {
      const id = Number(e.EmployeeID);
      const active = Number(e.IsActive) === 1;
      const isSelf = id === holdingCurrentEmployeeId;
      const holdingCompanyId = Number(holdingContext?.HoldingCompanyID);
      const isHoldingLevelEmployee =
        Number(e.CompanyID) === holdingCompanyId;
      const canManageHoldingEmployee =
        isHoldingLevelEmployee && !isSelf;

      const assignments = activeSubs.map(s => {
        const hasAccess = Number(e.CompanyID) === Number(s.CompanyID) ||
          String(e.Subsidiaries || "").split(",").some(x => x.trim() === String(s.CompanyName));
        return hasAccess
          ? `<button type="button" class="holding-small"
               onclick="grantHoldingSubsidiaryAdmin(${id},${Number(s.CompanyID)})">
               Admin: ${holdingEscape(s.CompanyCode)}</button>`
          : "";
      }).join(" ");
      return `<tr>
        <td>${holdingEscape(e.EmployeeName)}</td>
        <td>${holdingEscape(e.Username)}</td>
        <td>${active ? "Active" : "Inactive"}</td>
        <td>${holdingEscape(e.Subsidiaries || "?")}</td>
        <td>
          ${canManageHoldingEmployee ? `
            <button type="button" class="holding-small"
              onclick="showHoldingEmployeeEditPanel(${id})">Edit</button>
            <button type="button" class="holding-small"
              onclick="runHoldingLifecycle('employee',${id},${active ? 1 : 0})">
              ${active ? "Deactivate / Delete" : "Reactivate / Delete"}</button>
          ` : ""}
          ${!isSelf ? `<button type="button" class="holding-small"
            onclick="showEmployeeAccessPanel(${id},'${holdingEscape(e.EmployeeName)}')">
            Assign subsidiary</button>` : ""}
          ${assignments}
          ${isSelf ? '<span class="muted">Your account</span>' : ""}
        </td>
      </tr>`;
    }).join("")}</tbody></table>`;
}


function renderHoldingClients() {
  const el = document.getElementById("holdingClientsList");
  if (!el) return;
  if (!holdingOverview.clients.length) {
    el.innerHTML = '<p class="muted">No tenant-shared clients found.</p>';
    return;
  }
  el.innerHTML = `<table class="holding-table">
    <thead><tr><th>Client</th><th>Contact</th><th>Email</th><th>Phone</th><th>City</th><th>Country</th><th>Status</th><th>Actions</th></tr></thead>
    <tbody>${holdingOverview.clients.map(c => {
      const id = Number(c.ClientID);
      const active = Number(c.IsActive) === 1;
      return `<tr>
        <td>${holdingEscape(c.CustomerName)}</td>
        <td>${holdingEscape(c.Contact)}</td>
        <td>${holdingEscape(c.Email)}</td>
        <td>${holdingEscape(c.Phone)}</td>
        <td>${holdingEscape(c.City)}</td>
        <td>${holdingEscape(c.Country)}</td>
        <td>${active ? "Active" : "Inactive"}</td>
        <td>
          <button type="button" class="holding-small"
            onclick="showHoldingClientEditPanel(${id})">Edit</button>
          <button type="button" class="holding-small"
            onclick="runHoldingLifecycle('client',${id},${active ? 1 : 0})">
            ${active ? "Deactivate / Delete" : "Reactivate / Delete"}</button>
        </td>
      </tr>`;
    }).join("")}</tbody></table>`;
}


async function runHoldingLifecycle(kind, recordId, isActive) {
  const choices = isActive
    ? "Type DEACTIVATE to preserve the record, or DELETE for permanent deletion."
    : "Type ACTIVATE to restore the record, or DELETE for permanent deletion.";
  const action = window.prompt(choices);
  if (!action) return;

  const normalized = action.trim().toUpperCase();
  const allowed = isActive ? ["DEACTIVATE", "DELETE"] : ["ACTIVATE", "DELETE"];
  if (!allowed.includes(normalized)) {
    holdingMessage("No action taken. Enter one of the requested words.", true);
    return;
  }

  const label = kind === "employee" ? "employee" :
    kind === "subsidiary" ? "subsidiary" : "shared client";
  if (!window.confirm(
    normalized === "DELETE"
      ? `Permanently delete this ${label}? This cannot be undone.`
      : `${normalized === "ACTIVATE" ? "Reactivate" : "Deactivate"} this ${label}?`
  )) return;

  const base = kind === "employee"
    ? `/api/holding-admin/employees/${recordId}/lifecycle`
    : kind === "subsidiary"
      ? `/api/holding-admin/subsidiaries/${recordId}/lifecycle`
      : `/api/holding-admin/clients/${recordId}/lifecycle`;

  try {
    const result = await api(base, {
      method: "POST",
      body: JSON.stringify({ Action: normalized.toLowerCase() })
    });
    holdingMessage(result.message || `${label} ${normalized.toLowerCase()}d.`);
    await loadHoldingOverview();
  } catch (e) {
    holdingMessage(`Could not ${normalized.toLowerCase()} ${label}: ${e.message}`, true);
  }
}

function showHoldingSubsidiaryEditPanel(companyId) {
  const item = holdingOverview.subsidiaries.find(
    x => Number(x.CompanyID) === Number(companyId)
  );
  if (!item) return holdingMessage("Subsidiary not found.", true);
  hideHoldingForms();
  holdingEditingSubsidiaryId = Number(companyId);
  document.getElementById("holdingEditSubsidiaryName").value = item.CompanyName || "";
  document.getElementById("holdingEditSubsidiaryCode").value = item.CompanyCode || "";
  document.getElementById("holdingSubsidiaryEditPanel").style.display = "block";
}

function cancelHoldingSubsidiaryEdit() {
  holdingEditingSubsidiaryId = null;
  const form = document.getElementById("holdingSubsidiaryEditForm");
  if (form) form.reset();
  const panel = document.getElementById("holdingSubsidiaryEditPanel");
  if (panel) panel.style.display = "none";
}

async function updateHoldingSubsidiary(event) {
  event.preventDefault();
  if (!holdingEditingSubsidiaryId) return;
  const payload = {
    CompanyName: document.getElementById("holdingEditSubsidiaryName").value.trim(),
    CompanyCode: document.getElementById("holdingEditSubsidiaryCode").value.trim()
  };
  try {
    await api(`/api/holding-admin/subsidiaries/${holdingEditingSubsidiaryId}`, {
      method: "PATCH", body: JSON.stringify(payload)
    });
    cancelHoldingSubsidiaryEdit();
    holdingMessage("Subsidiary updated.");
    await loadHoldingOverview();
  } catch (e) {
    holdingMessage("Could not update subsidiary: " + e.message, true);
  }
}

function showHoldingClientEditPanel(clientId) {
  const item = holdingOverview.clients.find(
    x => Number(x.ClientID) === Number(clientId)
  );
  if (!item) return holdingMessage("Shared client not found.", true);
  hideHoldingForms();
  holdingEditingClientId = Number(clientId);

  const fields = {
    holdingEditClientName: "CustomerName",
    holdingEditClientIDHonorary: "IDHonorary",
    holdingEditClientContact: "Contact",
    holdingEditClientEmail: "Email",
    holdingEditClientPhone: "Phone",
    holdingEditClientPhone2: "Phone2",
    holdingEditClientAddress: "Address",
    holdingEditClientBuilding: "Building",
    holdingEditClientStreet: "Street",
    holdingEditClientCity: "City",
    holdingEditClientRegion: "Region",
    holdingEditClientCountry: "Country",
    holdingEditClientNationality: "Nationality",
    holdingEditClientType: "ClientType",
    holdingEditClientTeamLeader: "TeamLeader",
    holdingEditClientIndustryID: "IndustryID"
  };
  Object.entries(fields).forEach(([elementId, key]) => {
    const input = document.getElementById(elementId);
    if (input) input.value = item[key] == null ? "" : item[key];
  });
  document.getElementById("holdingClientEditPanel").style.display = "block";
}

function cancelHoldingClientEdit() {
  holdingEditingClientId = null;
  const form = document.getElementById("holdingClientEditForm");
  if (form) form.reset();
  const panel = document.getElementById("holdingClientEditPanel");
  if (panel) panel.style.display = "none";
}

async function updateHoldingSharedClient(event) {
  event.preventDefault();
  if (!holdingEditingClientId) return;
  const value = id => document.getElementById(id).value.trim();
  const industry = value("holdingEditClientIndustryID");
  const payload = {
    CustomerName: value("holdingEditClientName"),
    IDHonorary: value("holdingEditClientIDHonorary") || null,
    Contact: value("holdingEditClientContact") || null,
    Email: value("holdingEditClientEmail") || null,
    Phone: value("holdingEditClientPhone") || null,
    Phone2: value("holdingEditClientPhone2") || null,
    Address: value("holdingEditClientAddress") || null,
    Building: value("holdingEditClientBuilding") || null,
    Street: value("holdingEditClientStreet") || null,
    City: value("holdingEditClientCity") || null,
    Region: value("holdingEditClientRegion") || null,
    Country: value("holdingEditClientCountry") || null,
    Nationality: value("holdingEditClientNationality") || null,
    ClientType: value("holdingEditClientType") || null,
    TeamLeader: value("holdingEditClientTeamLeader") || null,
    IndustryID: industry ? Number(industry) : null
  };
  try {
    await api(`/api/holding-admin/clients/${holdingEditingClientId}`, {
      method: "PATCH", body: JSON.stringify(payload)
    });
    cancelHoldingClientEdit();
    holdingMessage("Shared client updated.");
    await loadHoldingOverview();
  } catch (e) {
    holdingMessage("Could not update shared client: " + e.message, true);
  }
}

async function createHoldingSubsidiary(event) {
  event.preventDefault();
  try {
    const CompanyName = document.getElementById("holdingSubsidiaryName").value.trim();
    const CompanyCode = document.getElementById("holdingSubsidiaryCode").value.trim().toUpperCase();
    await api("/api/holding-admin/subsidiaries", {
      method: "POST", body: JSON.stringify({ CompanyName, CompanyCode })
    });
    event.target.reset();
    hideHoldingForms();
    holdingMessage("Subsidiary created.");
    await loadHoldingOverview();
  } catch (e) {
    holdingMessage("Could not create subsidiary: " + e.message, true);
  }
}

async function createHoldingEmployee(event) {
  event.preventDefault();
  const CompanyIDs = Array.from(
    document.querySelectorAll('input[name="holdingEmployeeCompany"]:checked')
  ).map(input => Number(input.value));
  if (!CompanyIDs.length) {
    holdingMessage("Select at least one subsidiary for this employee.", true);
    return;
  }
  try {
    const payload = {
      EmployeeName: document.getElementById("holdingEmployeeName").value.trim(),
      Username: document.getElementById("holdingEmployeeUsername").value.trim(),
      Password: document.getElementById("holdingEmployeePassword").value,
      CompanyIDs
    };
    await api("/api/holding-admin/employees", {
      method: "POST", body: JSON.stringify(payload)
    });
    event.target.reset();
    hideHoldingForms();
    holdingMessage("Employee created and assigned to the selected subsidiaries.");
    await loadHoldingOverview();
  } catch (e) {
    holdingMessage("Could not create employee: " + e.message, true);
  }
}

function showHoldingEmployeeEditPanel(employeeId) {
  const employee = holdingOverview.employees.find(
    item => Number(item.EmployeeID) === Number(employeeId)
  );
  if (!employee) {
    holdingMessage("Employee could not be found in the holding list.", true);
    return;
  }

  hideHoldingForms();
  hideEmployeeAccessPanel();

  holdingEditingEmployeeId = Number(employee.EmployeeID);
  document.getElementById("holdingEditEmployeeName").value =
    employee.EmployeeName || "";
  document.getElementById("holdingEditEmployeeUsername").value =
    employee.Username || "";
  document.getElementById("holdingEditEmployeePassword").value = "";

  const panel = document.getElementById("holdingEmployeeEditPanel");
  if (panel) panel.style.display = "block";
}

function cancelHoldingEmployeeEdit() {
  hideHoldingForms();
  const form = document.getElementById("holdingEmployeeEditForm");
  if (form) form.reset();
}

async function updateHoldingEmployee(event) {
  event.preventDefault();
  if (!holdingEditingEmployeeId) return;

  const payload = {
    EmployeeName: document.getElementById("holdingEditEmployeeName").value.trim(),
    Username: document.getElementById("holdingEditEmployeeUsername").value.trim()
  };
  const password =
    document.getElementById("holdingEditEmployeePassword").value;
  if (password) payload.Password = password;

  try {
    await api(`/api/holding-admin/employees/${holdingEditingEmployeeId}`, {
      method: "PATCH",
      body: JSON.stringify(payload)
    });

    cancelHoldingEmployeeEdit();
    holdingMessage("Employee profile updated. Subsidiary access and roles were preserved.");
    await loadHoldingOverview();
  } catch (e) {
    holdingMessage("Could not update employee: " + e.message, true);
  }
}

function showEmployeeAccessPanel(employeeId, employeeName) {
  hideHoldingForms();
  holdingSelectedEmployeeId = Number(employeeId);
  const panel = document.getElementById("holdingEmployeeAccessPanel");
  const title = document.getElementById("holdingAccessEmployeeTitle");
  const select = document.getElementById("holdingAccessCompany");
  if (!panel || !select) return;
  title.textContent = "Assign " + employeeName + " to another subsidiary";
  select.innerHTML = holdingOverview.subsidiaries
    .filter(s => Number(s.IsActive) === 1)
    .map(s => `<option value="${Number(s.CompanyID)}">${holdingEscape(s.CompanyName)}</option>`)
    .join("");
  panel.style.display = "block";
}

function hideEmployeeAccessPanel() {
  const panel = document.getElementById("holdingEmployeeAccessPanel");
  if (panel) panel.style.display = "none";
  holdingSelectedEmployeeId = null;
}

async function addHoldingEmployeeAccess() {
  if (!holdingSelectedEmployeeId) return;
  const companyId = Number(document.getElementById("holdingAccessCompany").value);
  if (!companyId) return;
  try {
    await api(`/api/holding-admin/employees/${holdingSelectedEmployeeId}/access`, {
      method: "POST", body: JSON.stringify({ CompanyID: companyId })
    });
    hideEmployeeAccessPanel();
    holdingMessage("Subsidiary access added.");
    await loadHoldingOverview();
  } catch (e) {
    holdingMessage("Could not assign subsidiary access: " + e.message, true);
  }
}

async function grantHoldingSubsidiaryAdmin(employeeId, companyId) {
  if (!confirm("Grant this employee subsidiary administrator privileges for this subsidiary?")) return;
  try {
    await api(`/api/holding-admin/employees/${employeeId}/subsidiaries/${companyId}/role`, {
      method: "PUT",
      body: JSON.stringify({ RoleCode: "subsidiary_administrator" })
    });
    holdingMessage("Subsidiary administrator role granted.");
    await loadHoldingOverview();
  } catch (e) {
    holdingMessage("Could not grant subsidiary administrator role: " + e.message, true);
  }
}

async function createHoldingSharedClient(event) {
  event.preventDefault();
  const value = id => document.getElementById(id).value.trim();
  const payload = {
    CustomerName: value("holdingClientName"),
    Contact: value("holdingClientContact") || null,
    Email: value("holdingClientEmail") || null,
    Phone: value("holdingClientPhone") || null,
    Phone2: value("holdingClientPhone2") || null,
    Address: value("holdingClientAddress") || null,
    Building: value("holdingClientBuilding") || null,
    Street: value("holdingClientStreet") || null,
    City: value("holdingClientCity") || null,
    Region: value("holdingClientRegion") || null,
    Country: value("holdingClientCountry") || null,
    Nationality: value("holdingClientNationality") || null,
    ClientType: value("holdingClientType") || null,
    TeamLeader: value("holdingClientTeamLeader") || null
  };
  try {
    await api("/api/holding-admin/clients", {
      method: "POST", body: JSON.stringify(payload)
    });
    event.target.reset();
    hideHoldingForms();
    holdingMessage("Tenant-shared client created.");
    await loadHoldingOverview();
  } catch (e) {
    holdingMessage("Could not create shared client: " + e.message, true);
  }
}

// ============================================================
// BOOTSTRAP
// ============================================================

if (token) {
  (async () => {
    // Holding sessions have no operational CompanyID. Restore them
    // through the dedicated holding-context endpoint first.
    try {
      const holdingUser = await api("/api/me/holding");
      await openHoldingDashboard(holdingUser);
      return;
    } catch (holdingError) {
      if (holdingError.status === 401) {
        localStorage.removeItem("token");
        token = "";
        return;
      }
      if (holdingError.status !== 403) {
        console.error("Holding session restoration failed:", holdingError);
        return;
      }
    }

    try {
      const user = await api("/api/me");
      await openEmployeeApplication(user);
      return;

    } catch (e) {
      if (e.status === 401) {
        localStorage.removeItem("token");
        token = "";
        return;
      }

      if (e.status !== 403) {
        console.error("Session restoration failed:", e);
        return;
      }
    }

    // A pending authenticated session cannot access /api/me
    // until the employee selects a working company.
    try {
      const result = await api("/api/auth/company-options");
      showCompanySelection(result.companies || []);

    } catch (optionsError) {
      // The session may have been completed in another browser tab.
      if (optionsError.status === 409) {
        try {
          const user = await api("/api/me");
          await openEmployeeApplication(user);
          return;

        } catch (retryError) {
          if (retryError.status === 401) {
            localStorage.removeItem("token");
            token = "";
          } else {
            console.error("Session restoration retry failed:", retryError);
          }
          return;
        }
      }

      if (optionsError.status === 401) {
        localStorage.removeItem("token");
        token = "";
      } else {
        console.error("Company options could not be restored:", optionsError);
      }
    }
  })();
}
function hideMainViews() {
    const views = [
        "homeDashboard",
        "holdingDashboard",
        "listView",
        "tableView",
        "missionView",
        "teamTableView",
        "adminView",
        "adminTabSections",
        "timeLogsView",
        "noWork"
    ];

    views.forEach(id => {
        const element = document.getElementById(id);
        if (element) {
            element.style.display = "none";
        }
    });
}
