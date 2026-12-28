const MAX_DOM_LINES = 2500;
const FAULT_RE = /(?<![A-Za-z0-9_])(HardFault(?:_Handler)?|BusFault(?:_Handler)?|MemManage(?:_Handler)?|UsageFault(?:_Handler)?|assert_failed|assert_param|Error_Handler|SCB->(?:CFSR|BFAR|HFSR)|\[ERR\])/i;
const PAGE_CITE_RE = /(\[P\.(\d{1,4})\]|\bP\.(\d{1,4})\b|第\s*(\d{1,4})\s*页)/g;

const state = {
  connected: false,
  mode: "idle",
  ports: [],
  chips: [],
  activeChipDetail: null,
  filterMode: "ALL",
  filterQuery: "",
  entries: [],
  faults: [],
  selectedFaultId: null,
  manuals: [],
  modalChipId: null,
  modalPage: 1,
  modalMaxPage: 1,
  modalZoom: 100,
  aiFaultId: null,
  aiSelectedLog: "",
  aiPeripheralSnapshot: "",
  aiPeripheralHint: null,
  lastPeripheralAudit: null,
  lastAiReportMarkdown: "",
  aiStreaming: false,
  debugConfig: null,
  ws: null,
};

const els = {
  connLed: document.getElementById("connLed"),
  chipSelect: document.getElementById("chipSelect"),
  portSelect: document.getElementById("portSelect"),
  refreshPortsBtn: document.getElementById("refreshPortsBtn"),
  baudSelect: document.getElementById("baudSelect"),
  connectBtn: document.getElementById("connectBtn"),
  burstBtn: document.getElementById("burstBtn"),
  statStatus: document.getElementById("statStatus"),
  statThroughput: document.getElementById("statThroughput"),
  statLinesSec: document.getElementById("statLinesSec"),
  statRing: document.getElementById("statRing"),
  statDropsFaults: document.getElementById("statDropsFaults"),
  statLogFile: document.getElementById("statLogFile"),
  filterInput: document.getElementById("filterInput"),
  autoScrollChk: document.getElementById("autoScrollChk"),
  clearBtn: document.getElementById("clearBtn"),
  logViewport: document.getElementById("logViewport"),
  txForm: document.getElementById("txForm"),
  txEncoding: document.getElementById("txEncoding"),
  txEnding: document.getElementById("txEnding"),
  txInput: document.getElementById("txInput"),
  chipArchBadge: document.getElementById("chipArchBadge"),
  chipMetaGrid: document.getElementById("chipMetaGrid"),
  memSearch: document.getElementById("memSearch"),
  memTableBody: document.getElementById("memTableBody"),
  faultCountBadge: document.getElementById("faultCountBadge"),
  faultTimeline: document.getElementById("faultTimeline"),
  faultLatencyBadge: document.getElementById("faultLatencyBadge"),
  faultDetailBody: document.getElementById("faultDetailBody"),
  toggleManualBtn: document.getElementById("toggleManualBtn"),
  manualAnalyzeBox: document.getElementById("manualAnalyzeBox"),
  manualDumpInput: document.getElementById("manualDumpInput"),
  runManualAnalyzeBtn: document.getElementById("runManualAnalyzeBtn"),
  clearFaultsBtn: document.getElementById("clearFaultsBtn"),
  swdReadBtn: document.getElementById("swdReadBtn"),
  toggleDebugCfgBtn: document.getElementById("toggleDebugCfgBtn"),
  debugConfigBox: document.getElementById("debugConfigBox"),
  debugCfgStatus: document.getElementById("debugCfgStatus"),
  debugElfPathInput: document.getElementById("debugElfPathInput"),
  debugAddr2lineInput: document.getElementById("debugAddr2lineInput"),
  debugOpenocdInput: document.getElementById("debugOpenocdInput"),
  debugInterfaceInput: document.getElementById("debugInterfaceInput"),
  debugTargetInput: document.getElementById("debugTargetInput"),
  saveDebugCfgBtn: document.getElementById("saveDebugCfgBtn"),
  swdNoticeBox: document.getElementById("swdNoticeBox"),
  ragManualBadge: document.getElementById("ragManualBadge"),
  ragManualInfo: document.getElementById("ragManualInfo"),
  ragPdfPathInput: document.getElementById("ragPdfPathInput"),
  ragIngestBtn: document.getElementById("ragIngestBtn"),
  ragPdfFileInput: document.getElementById("ragPdfFileInput"),
  ragUploadBtn: document.getElementById("ragUploadBtn"),
  ragLatencyBadge: document.getElementById("ragLatencyBadge"),
  ragSearchForm: document.getElementById("ragSearchForm"),
  ragPeriphSelect: document.getElementById("ragPeriphSelect"),
  ragQueryInput: document.getElementById("ragQueryInput"),
  ragResults: document.getElementById("ragResults"),
  pdfModal: document.getElementById("pdfModal"),
  pdfModalTitle: document.getElementById("pdfModalTitle"),
  pdfPrevBtn: document.getElementById("pdfPrevBtn"),
  pdfNextBtn: document.getElementById("pdfNextBtn"),
  pdfOpenRawLink: document.getElementById("pdfOpenRawLink"),
  pdfCloseBtn: document.getElementById("pdfCloseBtn"),
  pdfPageImg: document.getElementById("pdfPageImg"),
  llmModeBadge: document.getElementById("llmModeBadge"),
  toggleLlmCfgBtn: document.getElementById("toggleLlmCfgBtn"),
  llmConfigBox: document.getElementById("llmConfigBox"),
  llmBaseUrlInput: document.getElementById("llmBaseUrlInput"),
  llmModelInput: document.getElementById("llmModelInput"),
  llmApiKeyInput: document.getElementById("llmApiKeyInput"),
  saveLlmCfgBtn: document.getElementById("saveLlmCfgBtn"),
  aiTargetLabel: document.getElementById("aiTargetLabel"),
  aiClearTargetBtn: document.getElementById("aiClearTargetBtn"),
  aiDiagnoseForm: document.getElementById("aiDiagnoseForm"),
  aiMacroInput: document.getElementById("aiMacroInput"),
  aiQuestionInput: document.getElementById("aiQuestionInput"),
  aiSubmitBtn: document.getElementById("aiSubmitBtn"),
  aiTtftBadge: document.getElementById("aiTtftBadge"),
  aiCitationsBar: document.getElementById("aiCitationsBar"),
  aiReasoningWrap: document.getElementById("aiReasoningWrap"),
  aiReasoningText: document.getElementById("aiReasoningText"),
  aiReportBody: document.getElementById("aiReportBody"),
  auditBadge: document.getElementById("auditBadge"),
  auditPeriphSelect: document.getElementById("auditPeriphSelect"),
  auditIncludeRccChk: document.getElementById("auditIncludeRccChk"),
  auditSwdBtn: document.getElementById("auditSwdBtn"),
  auditAskAiBtn: document.getElementById("auditAskAiBtn"),
  auditResultBox: document.getElementById("auditResultBox"),
  svdCountBadge: document.getElementById("svdCountBadge"),
  svdFileInput: document.getElementById("svdFileInput"),
  svdChipIdInput: document.getElementById("svdChipIdInput"),
  svdUploadBtn: document.getElementById("svdUploadBtn"),
  svdImportStatus: document.getElementById("svdImportStatus"),
  workspaceMain: document.getElementById("workspaceMain"),
  workspaceResizer: document.getElementById("workspaceResizer"),
  emptyWelcome: document.getElementById("emptyWelcome"),
  welcomeDemoSerialBtn: document.getElementById("welcomeDemoSerialBtn"),
  welcomeDemoAuditBtn: document.getElementById("welcomeDemoAuditBtn"),
  welcomePasteFaultBtn: document.getElementById("welcomePasteFaultBtn"),
  copyAiReportBtn: document.getElementById("copyAiReportBtn"),
  pdfZoomOutBtn: document.getElementById("pdfZoomOutBtn"),
  pdfZoomResetBtn: document.getElementById("pdfZoomResetBtn"),
  pdfZoomInBtn: document.getElementById("pdfZoomInBtn"),
  pdfModalBody: document.getElementById("pdfModalBody"),
  statusBar: document.getElementById("statusBar"),
  toastStack: document.getElementById("toastStack"),
};

async function apiJson(url, options = {}) {
  const headers = options.body instanceof FormData ? {} : { "Content-Type": "application/json" };
  const resp = await fetch(url, {
    headers,
    ...options,
  });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(err.detail || resp.statusText);
  }
  return resp.json();
}

function formatTs(ms) {
  const d = new Date(ms);
  const pad = (n, len = 2) => String(n).padStart(len, "0");
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}.${pad(d.getMilliseconds(), 3)}`;
}

function el(tag, className, textContent = "") {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (textContent) node.textContent = textContent;
  return node;
}

function showToast(kind, message, durationMs = 3600) {
  if (!els.toastStack) return;
  const item = el("div", `toast-item ${kind || "info"}`, message);
  els.toastStack.appendChild(item);
  setTimeout(() => {
    item.remove();
  }, durationMs);
}

async function copyText(text, successMsg = "已复制到剪贴板") {
  if (!text) return;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
    } else {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
    }
    showToast("ok", successMsg, 2200);
  } catch (err) {
    showToast("err", `复制失败: ${err.message}`);
  }
}

function syncWelcomeVisibility() {
  if (!els.emptyWelcome) return;
  els.emptyWelcome.classList.toggle("hidden", state.entries.length > 0);
}

function switchSideTab(tabName) {
  document.querySelectorAll(".side-tab").forEach((t) => {
    t.classList.toggle("active", t.dataset.tab === tabName);
  });
  document.getElementById("tabFaults").classList.toggle("active", tabName === "faults");
  document.getElementById("tabAi").classList.toggle("active", tabName === "ai");
  document.getElementById("tabRag").classList.toggle("active", tabName === "rag");
  document.getElementById("tabChip").classList.toggle("active", tabName === "chip");
}

function matchesFilter(entry) {
  if (state.filterMode === "TX" && entry.direction !== "TX") return false;
  if (state.filterMode === "SYS" && entry.direction !== "SYS") return false;
  if (state.filterMode === "FAULT" && !FAULT_RE.test(entry.text)) return false;
  if (state.filterQuery && !entry.text.toLowerCase().includes(state.filterQuery)) return false;
  return true;
}

function buildLineNode(entry) {
  const row = el("div", "log-line");
  if (entry.direction === "TX") row.classList.add("is-tx");
  else if (entry.direction === "SYS") row.classList.add("is-sys");
  else if (FAULT_RE.test(entry.text)) row.classList.add("is-fault");

  row.append(
    el("span", "log-ts", `[${formatTs(entry.timestamp_ms)}]`),
    el("span", "log-seq", `#${entry.seq_id}`),
    el("span", "log-dir", entry.direction),
    el("span", "", entry.text)
  );

  if (entry.direction === "RX") {
    const askBtn = el("button", "log-ask-btn", "问AI");
    askBtn.type = "button";
    askBtn.title = "基于本条日志与手册 RAG 发起诊断追问";
    askBtn.addEventListener("click", () => {
      askAiForLogLine(entry.text);
    });
    row.appendChild(askBtn);
  }
  return row;
}

function renderAllEntries() {
  syncWelcomeVisibility();
  const frag = document.createDocumentFragment();
  for (const entry of state.entries) {
    if (matchesFilter(entry)) {
      frag.appendChild(buildLineNode(entry));
    }
  }
  els.logViewport.replaceChildren(frag);
  if (els.autoScrollChk.checked) {
    els.logViewport.scrollTop = els.logViewport.scrollHeight;
  }
}

function appendEntries(newLines) {
  if (!newLines.length) return;
  for (const entry of newLines) {
    state.entries.push(entry);
  }
  syncWelcomeVisibility();
  if (state.entries.length > MAX_DOM_LINES) {
    state.entries.splice(0, state.entries.length - MAX_DOM_LINES);
    renderAllEntries();
    return;
  }

  const frag = document.createDocumentFragment();
  let appended = 0;
  for (const entry of newLines) {
    if (matchesFilter(entry)) {
      frag.appendChild(buildLineNode(entry));
      appended += 1;
    }
  }
  if (appended > 0) {
    els.logViewport.appendChild(frag);
    if (els.autoScrollChk.checked) {
      els.logViewport.scrollTop = els.logViewport.scrollHeight;
    }
  }
}

function updateTelemetry(t) {
  state.connected = t.connected;
  state.mode = t.mode;

  els.connLed.classList.toggle("online", t.connected);
  if (els.statusBar) els.statusBar.classList.toggle("online", t.connected);
  els.connectBtn.textContent = t.connected
    ? (t.mode === "virtual" ? "停止仿真" : "断开串口")
    : "连接";
  els.connectBtn.classList.toggle("btn-danger", t.connected);
  els.connectBtn.classList.toggle("btn-primary", !t.connected);
  els.burstBtn.disabled = !(t.connected && t.mode === "virtual");

  els.statStatus.textContent = t.connected ? `${t.port} · ${t.baudrate}` : "IDLE";
  const kbPerSec = (t.rx_bytes_per_sec / 1024).toFixed(1);
  const bpsStr = Math.round(t.equiv_bps).toLocaleString();
  els.statThroughput.textContent = `${kbPerSec} KB/s (${bpsStr} bps)`;
  els.statLinesSec.textContent = `${Math.round(t.rx_lines_per_sec)} /s (Total ${t.rx_lines_total.toLocaleString()})`;
  els.statRing.textContent = `${t.ring_size.toLocaleString()} / ${t.ring_capacity.toLocaleString()} (覆盖 ${t.ring_overwrites})`;
  els.statDropsFaults.textContent = `${t.ingest_dropped} drops · ${state.faults.length} faults`;
  els.statDropsFaults.classList.toggle("has-fault", state.faults.length > 0);
  els.statDropsFaults.classList.toggle("ok", state.faults.length === 0 && t.ingest_dropped === 0);
  els.statLogFile.textContent = t.log_file_path ? t.log_file_path.split(/[\\/]/).pop() : "Not recording";
}

function renderFaultTimeline() {
  els.faultCountBadge.textContent = String(state.faults.length);
  if (!state.faults.length) {
    els.faultTimeline.replaceChildren(
      el("div", "empty-hint", "尚未捕获故障。连接虚拟仿真器并点击底部 BusFault / Div0 / Assert 可立即触发测试。")
    );
    els.faultLatencyBadge.textContent = "-";
    els.faultDetailBody.replaceChildren(
      el("div", "empty-hint", "从上方时间轴选择一个故障事件以查看 CFSR/HFSR/BFAR 位域展开与故障前上下文窗口。")
    );
    return;
  }

  const frag = document.createDocumentFragment();
  for (const fault of state.faults) {
    const card = el("div", "fault-item");
    if (fault.fault_id === state.selectedFaultId) card.classList.add("selected");

    const top = el("div", "fault-item-top");
    const left = el("span", `fault-sev ${fault.severity}`, `${fault.fault_id} · ${fault.fault_kind}`);
    const right = el("span", "", `${formatTs(fault.timestamp_ms)} (${fault.decode_latency_ms}ms)`);
    top.append(left, right);

    const hitText = fault.peripheral_hits.length
      ? `${fault.peripheral_hits[0].region_name} @ ${fault.peripheral_hits[0].address_hex}`
      : fault.summary_hints[0] || fault.dump_lines[0] || "";
    const sub = el("div", "fault-item-sub", hitText);

    card.append(top, sub);
    card.addEventListener("click", () => {
      state.selectedFaultId = fault.fault_id;
      renderFaultTimeline();
      renderFaultDetail();
    });
    frag.appendChild(card);
  }
  els.faultTimeline.replaceChildren(frag);
}

function renderFaultDetail() {
  const fault = state.faults.find((f) => f.fault_id === state.selectedFaultId) || state.faults[0];
  if (!fault) return;
  state.selectedFaultId = fault.fault_id;
  els.faultLatencyBadge.textContent = `${fault.decode_latency_ms} ms · ${fault.arch}`;

  const frag = document.createDocumentFragment();

  const actionBar = el("div", "inline-ctrl");
  const aiBtn = el("button", "btn btn-primary btn-xs", "AI 诊断");
  aiBtn.addEventListener("click", () => diagnoseFaultWithAi(fault));
  const ragBtn = el("button", "btn btn-accent btn-xs", "检索手册");
  ragBtn.addEventListener("click", async () => {
    switchSideTab("rag");
    els.ragQueryInput.value = fault.rag_query;
    const hitPeriph = fault.peripheral_hits[0]?.region_name || "";
    if (hitPeriph && Array.from(els.ragPeriphSelect.options).some((o) => o.value === hitPeriph)) {
      els.ragPeriphSelect.value = hitPeriph;
    } else {
      els.ragPeriphSelect.value = "";
    }
    await runRagSearch();
  });
  const symBtn = el("button", "btn btn-xs", "解析源码");
  symBtn.title = "使用 ELF + arm-none-eabi-addr2line 定位 PC/LR 源码行";
  symBtn.addEventListener("click", () => symbolizeFault(fault, symBtn));
  actionBar.append(aiBtn, ragBtn, symBtn);
  frag.appendChild(actionBar);

  if (fault.summary_hints.length) {
    const hintBox = el("div", "hint-box");
    for (const hint of fault.summary_hints) {
      hintBox.appendChild(el("div", "", `• ${hint}`));
    }
    frag.appendChild(hintBox);
  }

  const locs = fault.source_locations || [];
  if (locs.length) {
    frag.appendChild(el("div", "section-sub", `源码精确位置 (${locs.length} 处 · ELF/addr2line)`));
    for (const loc of locs) {
      const card = el("div", "src-loc-card");
      const head = el("div", "src-loc-head");
      const title = el("div", "src-loc-title");
      title.append(el("span", "src-role-pill", loc.role), el("span", "", `${loc.function}()`));
      const locMeta = el(
        "span",
        "src-file-loc",
        `${loc.short_file || loc.file}:${loc.line} @ ${loc.address_hex}`
      );
      head.append(title, locMeta);
      card.appendChild(head);

      if (loc.inlined_by && loc.inlined_by.length) {
        card.appendChild(el("div", "src-inlined", `内联调用链: ${loc.inlined_by.join(" <- ")}`));
      }
      if (loc.file) {
        card.appendChild(el("div", "src-fullpath", loc.file));
      }

      if (loc.snippet && loc.snippet.length) {
        const snipBox = el("div", "src-snippet");
        for (const s of loc.snippet) {
          const lineRow = el("div", s.is_target ? "src-line is-target" : "src-line");
          lineRow.append(
            el("span", "src-ln", `${s.is_target ? "▶" : " "} ${s.line_no}`),
            el("span", "src-code", s.text)
          );
          snipBox.appendChild(lineRow);
        }
        card.appendChild(snipBox);
      }
      frag.appendChild(card);
    }
  } else if (fault.metadata && (fault.metadata.PC || fault.metadata.LR || fault.metadata.HALT_PC)) {
    const hint = el(
      "div",
      "empty-hint",
      "尚未定位 C 源码行：点击上方「ELF / SWD」配置对应 .elf 文件后，点「解析源码」即可展开源码上下文。"
    );
    frag.appendChild(hint);
  }

  if (fault.registers.length) {
    frag.appendChild(el("div", "section-sub", "解码寄存器与位域 (Deterministic Bitfields)"));
    for (const reg of fault.registers) {
      const regCard = el("div", "reg-card");
      const head = el("div", "reg-head");
      head.append(el("span", "reg-name", reg.name), el("span", "reg-hex", reg.raw_hex));
      regCard.appendChild(head);

      if (reg.note) {
        regCard.appendChild(el("div", "reg-note", reg.note));
      }
      if (reg.active_bits.length) {
        const bitList = el("div", "bit-list");
        for (const bit of reg.active_bits) {
          const row = el("div", "bit-row");
          row.append(
            el("span", "bit-tag", `[${bit.bit}] ${bit.group}.${bit.name}`),
            el("span", "", bit.meaning)
          );
          bitList.appendChild(row);
        }
        regCard.appendChild(bitList);
      }
      frag.appendChild(regCard);
    }
  }

  if (fault.rag_query) {
    frag.appendChild(el("div", "section-sub", "Stage 3 混合检索特征 Query"));
    frag.appendChild(el("div", "rag-preview", fault.rag_query));
  }

  frag.appendChild(el("div", "section-sub", `故障前滑动上下文窗口 (${fault.context_lines.length} 行)`));
  const ctxBox = el("div", "context-box");
  if (fault.context_lines.length) {
    for (const line of fault.context_lines) {
      ctxBox.appendChild(el("div", "", `#${line.seq_id} [${line.direction}] ${line.text}`));
    }
  } else {
    for (const line of fault.dump_lines) {
      ctxBox.appendChild(el("div", "", line));
    }
  }
  frag.appendChild(ctxBox);

  els.faultDetailBody.replaceChildren(frag);
}

function mergeFaults(incomingFaults, autoSelectNewest = false) {
  if (!incomingFaults || !incomingFaults.length) return;
  const byId = new Map(state.faults.map((f) => [f.fault_id, f]));
  for (const f of incomingFaults) {
    byId.set(f.fault_id, f);
  }
  state.faults = Array.from(byId.values()).sort((a, b) => b.event_seq - a.event_seq).slice(0, 100);
  if (autoSelectNewest || !state.selectedFaultId) {
    state.selectedFaultId = state.faults[0]?.fault_id || null;
  }
  renderFaultTimeline();
  renderFaultDetail();
}

/* ---------- Stage 4: DeepSeek Streaming & Safe Markdown with Clickable [P.xx] ---------- */

function appendInlineWithCitations(parent, text, chipId) {
  // Split inline code first (`...`) and bold (**...**) while turning [P.123] into clickable chips
  const codeParts = text.split(/(`[^`]+`)/g);
  for (const part of codeParts) {
    if (part.startsWith("`") && part.endsWith("`") && part.length >= 2) {
      parent.appendChild(el("code", "", part.slice(1, -1)));
      continue;
    }
    const boldParts = part.split(/(\*\*[^*]+\*\*)/g);
    for (const bPart of boldParts) {
      let targetParent = parent;
      let content = bPart;
      if (bPart.startsWith("**") && bPart.endsWith("**") && bPart.length >= 4) {
        const strong = document.createElement("strong");
        parent.appendChild(strong);
        targetParent = strong;
        content = bPart.slice(2, -2);
      }

      let lastIdx = 0;
      PAGE_CITE_RE.lastIndex = 0;
      let match;
      while ((match = PAGE_CITE_RE.exec(content)) !== null) {
        if (match.index > lastIdx) {
          targetParent.appendChild(document.createTextNode(content.slice(lastIdx, match.index)));
        }
        const pageNum = Number(match[2] || match[3] || match[4]);
        const chip = el("button", "page-jump-chip", `P.${pageNum}`);
        chip.type = "button";
        chip.title = `点击预览芯片手册第 ${pageNum} 页`;
        chip.addEventListener("click", () => openPdfPageModal(chipId, pageNum));
        targetParent.appendChild(chip);
        lastIdx = match.index + match[0].length;
      }
      if (lastIdx < content.length) {
        targetParent.appendChild(document.createTextNode(content.slice(lastIdx)));
      }
    }
  }
}

function renderSafeMarkdown(container, markdownText, chipId) {
  const frag = document.createDocumentFragment();
  const lines = markdownText.split(/\r?\n/);
  let inCode = false;
  let codeLines = [];
  let listEl = null;

  const flushList = () => {
    if (listEl) {
      frag.appendChild(listEl);
      listEl = null;
    }
  };

  for (const rawLine of lines) {
    const line = rawLine;
    if (line.trim().startsWith("```")) {
      flushList();
      if (!inCode) {
        inCode = true;
        codeLines = [];
      } else {
        const codeText = codeLines.join("\n");
        const wrap = el("div", "code-block-wrap");
        const copyBtn = el("button", "code-copy-btn", "复制");
        copyBtn.type = "button";
        copyBtn.addEventListener("click", () => copyText(codeText, "已复制代码片段"));
        const pre = el("pre", "");
        pre.textContent = codeText;
        wrap.append(copyBtn, pre);
        frag.appendChild(wrap);
        inCode = false;
        codeLines = [];
      }
      continue;
    }

    if (inCode) {
      codeLines.push(line);
      continue;
    }

    if (!line.trim()) {
      flushList();
      continue;
    }

    if (line.startsWith("### ")) {
      flushList();
      const h3 = el("h3", "");
      appendInlineWithCitations(h3, line.slice(4), chipId);
      frag.appendChild(h3);
    } else if (line.startsWith("## ")) {
      flushList();
      const h2 = el("h2", "");
      appendInlineWithCitations(h2, line.slice(3), chipId);
      frag.appendChild(h2);
    } else if (line.startsWith("> ")) {
      flushList();
      const q = el("div", "ai-quote");
      appendInlineWithCitations(q, line.slice(2), chipId);
      frag.appendChild(q);
    } else if (/^\s*[-*]\s+/.test(line)) {
      if (!listEl) {
        listEl = document.createElement("ul");
      }
      const li = document.createElement("li");
      appendInlineWithCitations(li, line.replace(/^\s*[-*]\s+/, ""), chipId);
      listEl.appendChild(li);
    } else {
      flushList();
      const p = document.createElement("p");
      appendInlineWithCitations(p, line, chipId);
      frag.appendChild(p);
    }
  }

  flushList();
  if (inCode && codeLines.length) {
    const pre = el("pre", "");
    pre.textContent = codeLines.join("\n");
    frag.appendChild(pre);
  }
  container.replaceChildren(frag);
}

async function loadLlmConfig() {
  const cfg = await apiJson("/api/llm/config");
  els.llmBaseUrlInput.value = cfg.base_url;
  els.llmModelInput.value = cfg.model;
  els.llmApiKeyInput.value = "";
  els.llmApiKeyInput.placeholder = cfg.has_api_key
    ? `已保存 (${cfg.api_key_masked})，留空保持不变`
    : "输入 DeepSeek API Key (sk-...)";
  els.llmModeBadge.textContent =
    cfg.effective_mode === "offline"
      ? "离线兜底模式"
      : `${cfg.effective_mode} · ${cfg.model}`;
}

function updateAiTargetBanner() {
  if (state.aiFaultId) {
    els.aiTargetLabel.textContent = `当前诊断对象：故障事件 ${state.aiFaultId}（含寄存器解码 + 前50行日志）`;
    els.aiClearTargetBtn.classList.remove("hidden");
  } else if (state.aiPeripheralSnapshot) {
    els.aiTargetLabel.textContent = `当前诊断对象：SWD 外设体检快照 (${state.aiPeripheralHint || "外设"})`;
    els.aiClearTargetBtn.classList.remove("hidden");
  } else if (state.aiSelectedLog) {
    const preview = state.aiSelectedLog.slice(0, 48);
    els.aiTargetLabel.textContent = `当前诊断对象：选中日志「${preview}${state.aiSelectedLog.length > 48 ? "..." : ""}」`;
    els.aiClearTargetBtn.classList.remove("hidden");
  } else {
    els.aiTargetLabel.textContent = "当前上下文：最近 50 行串口日志";
    els.aiClearTargetBtn.classList.add("hidden");
  }
}

async function diagnoseFaultWithAi(fault) {
  state.aiFaultId = fault.fault_id;
  state.aiSelectedLog = "";
  state.aiPeripheralSnapshot = "";
  state.aiPeripheralHint = null;
  updateAiTargetBanner();
  switchSideTab("ai");
  await startStreamingDiagnosis();
}

async function askAiForLogLine(logText) {
  state.aiFaultId = null;
  state.aiSelectedLog = logText;
  state.aiPeripheralSnapshot = "";
  state.aiPeripheralHint = null;
  updateAiTargetBanner();
  switchSideTab("ai");
  await startStreamingDiagnosis();
}

async function diagnosePeripheralWithAi() {
  const audit = state.lastPeripheralAudit;
  if (!audit || !audit.ok || !audit.summary_text) return;
  state.aiFaultId = null;
  state.aiSelectedLog = "";
  state.aiPeripheralSnapshot = audit.summary_text;
  state.aiPeripheralHint = audit.peripheral;
  updateAiTargetBanner();
  switchSideTab("ai");
  await startStreamingDiagnosis();
}

async function startStreamingDiagnosis() {
  if (state.aiStreaming) return;
  state.aiStreaming = true;
  els.aiSubmitBtn.disabled = true;
  els.aiTtftBadge.textContent = "推理中...";
  els.aiCitationsBar.replaceChildren();
  els.aiReasoningWrap.classList.add("hidden");
  els.aiReasoningText.textContent = "";
  state.lastAiReportMarkdown = "";
  els.copyAiReportBtn.classList.add("hidden");
  els.aiReportBody.replaceChildren(el("div", "empty-hint", "正在检索手册并等待首字响应..."));

  const chipId = els.chipSelect.value;
  let fullReport = "";
  let fullReasoning = "";

  try {
    const resp = await fetch("/api/diagnose/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        chip_id: chipId,
        fault_id: state.aiFaultId,
        question: els.aiQuestionInput.value.trim(),
        selected_log: state.aiSelectedLog,
        project_macros: els.aiMacroInput.value.trim(),
        peripheral_hint: state.aiPeripheralHint,
        peripheral_snapshot: state.aiPeripheralSnapshot,
        top_k: 4,
      }),
    });

    if (!resp.ok || !resp.body) {
      throw new Error(`HTTP ${resp.status}`);
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split("\n\n");
      buffer = parts.pop() || "";

      for (const frame of parts) {
        const line = frame.trim();
        if (!line.startsWith("data:")) continue;
        const evt = JSON.parse(line.slice(5).trim());

        if (evt.type === "meta") {
          els.aiTtftBadge.textContent = evt.model;
          const frag = document.createDocumentFragment();
          for (const cite of evt.citations || []) {
            const btn = el(
              "button",
              "page-jump-chip",
              `P.${cite.page_start} ${cite.register_name || cite.peripheral}`
            );
            btn.type = "button";
            btn.title = cite.section;
            btn.addEventListener("click", () => openPdfPageModal(cite.chip_id, cite.page_start));
            frag.appendChild(btn);
          }
          els.aiCitationsBar.replaceChildren(frag);
        } else if (evt.type === "reasoning") {
          els.aiReasoningWrap.classList.remove("hidden");
          fullReasoning += evt.text;
          els.aiReasoningText.textContent = fullReasoning;
        } else if (evt.type === "token") {
          fullReport += evt.text;
          state.lastAiReportMarkdown = fullReport;
          els.copyAiReportBtn.classList.remove("hidden");
          renderSafeMarkdown(els.aiReportBody, fullReport, chipId);
        } else if (evt.type === "done") {
          els.aiTtftBadge.textContent = `TTFT ${evt.ttft_ms}ms · 总耗时 ${evt.total_ms}ms`;
        } else if (evt.type === "error") {
          els.aiReportBody.replaceChildren(
            el("div", "hint-box", `DeepSeek 调用失败: ${evt.message}`)
          );
          els.aiTtftBadge.textContent = "ERROR";
        }
      }
    }
  } catch (err) {
    els.aiReportBody.replaceChildren(el("div", "hint-box", `诊断流中断: ${err.message}`));
    els.aiTtftBadge.textContent = "ERROR";
  } finally {
    state.aiStreaming = false;
    els.aiSubmitBtn.disabled = false;
  }
}

/* ---------- Stage 3: Manual RAG & PDF Preview ---------- */

async function refreshRagStatus() {
  const chipId = els.chipSelect.value;
  if (!chipId) return;
  state.manuals = await apiJson("/api/rag/manuals");
  const manual = state.manuals.find((m) => m.chip_id === chipId);
  if (!manual) {
    els.ragManualBadge.textContent = "未索引";
    els.ragManualInfo.textContent = `当前芯片 ${chipId} 尚未导入 PDF 参考手册。请填写本地路径或上传 PDF 后点击导入。`;
    els.ragPeriphSelect.replaceChildren(el("option", "", "全部外设"));
    els.ragPeriphSelect.firstChild.value = "";
    return;
  }

  state.modalMaxPage = manual.page_count;
  els.ragManualBadge.textContent = `${manual.chunk_count} 块`;
  els.ragManualInfo.textContent = `${manual.document_id} · 共 ${manual.page_count} 页 · ${manual.chunk_count} 个结构化块 (${manual.embedder_kind})`;

  const periphs = await apiJson(`/api/rag/manuals/${chipId}/peripherals`);
  const prev = els.ragPeriphSelect.value;
  els.ragPeriphSelect.replaceChildren();
  const allOpt = el("option", "", "全部外设");
  allOpt.value = "";
  els.ragPeriphSelect.appendChild(allOpt);
  for (const p of periphs) {
    const opt = el("option", "", p);
    opt.value = p;
    els.ragPeriphSelect.appendChild(opt);
  }
  if (prev && periphs.includes(prev)) {
    els.ragPeriphSelect.value = prev;
  }
}

function openPdfPageModal(chipId, pageNum) {
  state.modalChipId = chipId;
  state.modalPage = Math.max(1, Math.min(pageNum, state.modalMaxPage || 9999));
  updatePdfModalView();
  els.pdfModal.classList.remove("hidden");
}

function applyPdfZoom() {
  els.pdfZoomResetBtn.textContent = `${state.modalZoom}%`;
  if (state.modalZoom === 100) {
    els.pdfPageImg.style.width = "";
    els.pdfPageImg.style.maxWidth = "100%";
  } else {
    els.pdfPageImg.style.maxWidth = "none";
    els.pdfPageImg.style.width = `${state.modalZoom}%`;
  }
}

function updatePdfModalView() {
  const { modalChipId, modalPage } = state;
  if (!modalChipId) return;
  els.pdfModalTitle.textContent = `芯片手册原页预览 (${modalChipId.toUpperCase()} · 第 ${modalPage} 页)`;
  els.pdfPageImg.src = `/api/rag/manuals/${modalChipId}/page/${modalPage}.png`;
  els.pdfOpenRawLink.href = `/api/rag/manuals/${modalChipId}/pdf#page=${modalPage}`;
  els.pdfPrevBtn.disabled = modalPage <= 1;
  els.pdfNextBtn.disabled = modalPage >= (state.modalMaxPage || 9999);
  applyPdfZoom();
}

async function runRagSearch() {
  const chipId = els.chipSelect.value;
  const query = els.ragQueryInput.value.trim();
  if (!query) return;

  els.ragResults.replaceChildren(el("div", "empty-hint", "正在执行 BM25 + 向量语义混合检索..."));
  try {
    const resp = await apiJson("/api/rag/search", {
      method: "POST",
      body: JSON.stringify({
        chip_id: chipId,
        query,
        peripheral: els.ragPeriphSelect.value || null,
        top_k: 5,
      }),
    });
    els.ragLatencyBadge.textContent = `${resp.elapsed_ms} ms`;
    if (!resp.hits.length) {
      els.ragResults.replaceChildren(el("div", "empty-hint", "未命中相关手册段落，请确认已导入手册或放宽外设过滤。"));
      return;
    }

    const frag = document.createDocumentFragment();
    for (const hit of resp.hits) {
      const card = el("div", "rag-card");
      const head = el("div", "rag-card-head");
      head.appendChild(el("div", "rag-title", hit.section));

      const scores = el("div", "rag-scores");
      scores.append(
        el("span", "score-pill", hit.peripheral),
        el("span", "score-pill", hit.bm25_rank ? `BM25 #${hit.bm25_rank}` : "BM25 -"),
        el("span", "score-pill", hit.vector_rank ? `Vec #${hit.vector_rank}` : "Vec -"),
        el("span", "score-pill", `RRF ${hit.rrf_score.toFixed(4)}`)
      );
      head.appendChild(scores);
      card.appendChild(head);

      const snippetText = hit.content_markdown.length > 650
        ? hit.content_markdown.slice(0, 650) + "\n..."
        : hit.content_markdown;
      card.appendChild(el("pre", "rag-snippet", snippetText));

      const foot = el("div", "rag-card-foot");
      const pageLabel = hit.page_start === hit.page_end
        ? `P.${hit.page_start}`
        : `P.${hit.page_start}-${hit.page_end}`;
      const metaText = [hit.register_name, hit.offset_hex ? `偏移 ${hit.offset_hex}` : "", pageLabel]
        .filter(Boolean)
        .join(" · ");
      foot.appendChild(el("span", "", metaText));

      const jumpBtn = el("button", "btn btn-accent btn-xs", `${pageLabel} 预览原页`);
      jumpBtn.addEventListener("click", () => openPdfPageModal(hit.chip_id, hit.page_start));
      foot.appendChild(jumpBtn);

      card.appendChild(foot);
      frag.appendChild(card);
    }
    els.ragResults.replaceChildren(frag);
  } catch (err) {
    els.ragResults.replaceChildren(el("div", "empty-hint", `检索失败: ${err.message}`));
  }
}

function renderChipInspector() {
  const chip = state.activeChipDetail;
  if (!chip) return;
  els.chipArchBadge.textContent = chip.arch;
  els.chipMetaGrid.replaceChildren();
  const rows = [
    ["Chip ID", chip.chip_id],
    ["Model", chip.display_name],
    ["Vendor", chip.vendor || "-"],
    ["Manual", chip.manual?.document_id || "未绑定"],
    ["Signatures", `${chip.fault_patterns.length} rules`],
  ];
  for (const [k, v] of rows) {
    els.chipMetaGrid.append(el("div", "k", k), el("div", "v", v));
  }
  renderMemoryMap();
}

function renderMemoryMap() {
  const chip = state.activeChipDetail;
  if (!chip) return;
  const q = els.memSearch.value.trim().toLowerCase();
  const frag = document.createDocumentFragment();
  for (const r of chip.memory_map) {
    if (q && !r.name.toLowerCase().includes(q) && !r.start.toLowerCase().includes(q) && !r.bus.toLowerCase().includes(q)) {
      continue;
    }
    const tr = document.createElement("tr");
    for (const text of [r.name, r.bus, `${r.start}-${r.end}`]) {
      tr.appendChild(el("td", "", text));
    }
    frag.appendChild(tr);
  }
  els.memTableBody.replaceChildren(frag);
}

async function loadChips() {
  state.chips = await apiJson("/api/chips");
  els.chipSelect.replaceChildren();
  for (const c of state.chips) {
    const opt = document.createElement("option");
    opt.value = c.chip_id;
    opt.textContent = c.display_name;
    els.chipSelect.appendChild(opt);
  }
  if (state.chips.length) {
    await selectChip(state.chips[0].chip_id, false);
  }
}

async function selectChip(chipId, notifyBackend = true) {
  els.chipSelect.value = chipId;
  state.activeChipDetail = await apiJson(`/api/chips/${chipId}`);
  renderChipInspector();
  await refreshRagStatus();
  await loadInspectablePeripherals(chipId);
  if (notifyBackend) {
    const t = await apiJson(`/api/chips/${chipId}/activate`, { method: "POST" });
    updateTelemetry(t);
  }
}

async function loadInspectablePeripherals(chipId) {
  try {
    const items = await apiJson(`/api/chips/${chipId}/peripherals/inspectable`);
    const prev = els.auditPeriphSelect.value;
    els.auditPeriphSelect.replaceChildren();
    if (!items.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "未导入 SVD 寄存器表";
      els.auditPeriphSelect.appendChild(opt);
      els.svdCountBadge.textContent = "待导入 SVD";
      return;
    }
    els.svdCountBadge.textContent = `SVD 就绪 (${items.length} 外设)`;
    for (const item of items) {
      const opt = document.createElement("option");
      opt.value = item.name;
      opt.textContent = `${item.name} (${item.register_count} regs)`;
      els.auditPeriphSelect.appendChild(opt);
    }
    if (prev && items.some((i) => i.name === prev)) {
      els.auditPeriphSelect.value = prev;
    }
  } catch (err) {
    els.svdCountBadge.textContent = "SVD 加载失败";
  }
}

function renderPeripheralAudit(resp) {
  state.lastPeripheralAudit = resp;
  const frag = document.createDocumentFragment();
  if (!resp.ok) {
    els.auditBadge.textContent = "读取失败";
    els.auditAskAiBtn.classList.add("hidden");
    const errDiv = el("div", "audit-alert critical", resp.error || "SWD 外设读取失败");
    frag.appendChild(errDiv);
    els.auditResultBox.replaceChildren(frag);
    return;
  }

  els.auditBadge.textContent = `${resp.peripheral} · ${resp.mode.toUpperCase()} (${resp.elapsed_ms}ms)`;
  els.auditAskAiBtn.classList.remove("hidden");

  if (resp.health_alerts && resp.health_alerts.length) {
    const alertsWrap = el("div", "audit-alerts");
    for (const a of resp.health_alerts) {
      alertsWrap.appendChild(
        el("div", `audit-alert ${a.severity}`, `[${a.severity.toUpperCase()}] ${a.register_name}.${a.field}: ${a.message}`)
      );
    }
    frag.appendChild(alertsWrap);
  }

  for (const reg of resp.registers || []) {
    const card = el("div", "reg-card");
    const head = el("div", "reg-head");
    const left = el("span", "reg-name", `${reg.peripheral}_${reg.name} @ ${reg.address_hex}`);
    const right = el("span", "reg-hex", `${reg.raw_hex}`);
    head.append(left, right);
    if (reg.differs_from_reset) {
      head.appendChild(el("span", "diff-pill", `!= 复位 ${reg.reset_hex}`));
    }
    card.appendChild(head);

    const activeFields = (reg.fields || []).filter((f) => f.is_nonzero);
    if (activeFields.length) {
      const pills = el("div", "audit-field-pills");
      for (const f of activeFields) {
        const pill = el("span", "audit-field-pill nonzero", `${f.name}${f.bit_range}=${f.value_hex}`);
        if (f.meaning) pill.title = f.meaning;
        pills.appendChild(pill);
      }
      card.appendChild(pills);
    } else {
      card.appendChild(el("div", "empty-hint", "全部位域为 0"));
    }
    frag.appendChild(card);
  }
  els.auditResultBox.replaceChildren(frag);
}

async function runPeripheralAudit(simulateScenario = "") {
  const chipId = els.chipSelect.value;
  let peripheral = els.auditPeriphSelect.value;
  if (simulateScenario === "i2c1_busy_hang") peripheral = "I2C1";
  if (simulateScenario === "usart1_no_clk" || simulateScenario === "usart1_ore_error") peripheral = "USART1";
  if (!peripheral) {
    showToast("warn", "请先在下方导入该芯片的 CMSIS-SVD 文件");
    return;
  }
  els.auditSwdBtn.disabled = true;
  els.auditBadge.textContent = simulateScenario ? "仿真读取中..." : "SWD 读取中...";
  try {
    const resp = await apiJson("/api/debug/swd/peripheral", {
      method: "POST",
      body: JSON.stringify({
        chip_id: chipId,
        peripheral,
        include_rcc: els.auditIncludeRccChk.checked,
        resume_after: true,
        simulate_scenario: simulateScenario,
      }),
    });
    renderPeripheralAudit(resp);
  } catch (err) {
    renderPeripheralAudit({ ok: false, error: err.message });
  } finally {
    els.auditSwdBtn.disabled = false;
  }
}

async function loadPorts() {
  state.ports = await apiJson("/api/serial/ports");
  const prev = els.portSelect.value;
  els.portSelect.replaceChildren();
  for (const p of state.ports) {
    const opt = document.createElement("option");
    opt.value = p.device;
    opt.dataset.virtual = String(p.is_virtual);
    opt.textContent = p.is_virtual ? `[虚拟仿真] ${p.device}` : `${p.device} - ${p.description}`;
    els.portSelect.appendChild(opt);
  }
  if (prev && state.ports.some((p) => p.device === prev)) {
    els.portSelect.value = prev;
  }
}

function connectWs() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${location.host}/ws/terminal`);
  state.ws = ws;

  ws.onmessage = (event) => {
    const msg = JSON.parse(event.data);
    if (msg.type === "snapshot") {
      state.entries = msg.lines.slice(-MAX_DOM_LINES);
      renderAllEntries();
      if (msg.faults) mergeFaults(msg.faults, true);
    } else if (msg.type === "delta") {
      appendEntries(msg.lines);
      if (msg.faults && msg.faults.length) {
        mergeFaults(msg.faults, true);
      }
    }
    if (msg.telemetry) {
      updateTelemetry(msg.telemetry);
    }
  };

  ws.onclose = () => {
    setTimeout(connectWs, 1200);
  };
}

document.querySelectorAll(".side-tab").forEach((tab) => {
  tab.addEventListener("click", () => switchSideTab(tab.dataset.tab));
});

els.toggleLlmCfgBtn.addEventListener("click", () => {
  els.llmConfigBox.classList.toggle("hidden");
});

document.querySelectorAll(".llm-preset").forEach((btn) => {
  btn.addEventListener("click", () => {
    els.llmBaseUrlInput.value = btn.dataset.url;
    els.llmModelInput.value = btn.dataset.model;
    if (btn.dataset.provider === "offline") {
      els.llmApiKeyInput.dataset.forceProvider = "offline";
    } else {
      els.llmApiKeyInput.dataset.forceProvider = "deepseek";
    }
  });
});

els.saveLlmCfgBtn.addEventListener("click", async () => {
  const body = {
    provider: els.llmApiKeyInput.dataset.forceProvider || "auto",
    base_url: els.llmBaseUrlInput.value.trim(),
    model: els.llmModelInput.value.trim(),
  };
  const key = els.llmApiKeyInput.value.trim();
  if (key) {
    body.api_key = key;
    if (body.provider === "offline") body.provider = "auto";
  }
  await apiJson("/api/llm/config", { method: "POST", body: JSON.stringify(body) });
  await loadLlmConfig();
  els.llmConfigBox.classList.add("hidden");
});

els.aiClearTargetBtn.addEventListener("click", () => {
  state.aiFaultId = null;
  state.aiSelectedLog = "";
  state.aiPeripheralSnapshot = "";
  state.aiPeripheralHint = null;
  updateAiTargetBanner();
});

els.auditSwdBtn.addEventListener("click", () => runPeripheralAudit(""));
els.auditAskAiBtn.addEventListener("click", diagnosePeripheralWithAi);
document.querySelectorAll(".audit-sim-btn").forEach((btn) => {
  btn.addEventListener("click", () => runPeripheralAudit(btn.dataset.sim || ""));
});

els.svdUploadBtn.addEventListener("click", async () => {
  const file = els.svdFileInput.files?.[0];
  if (!file) {
    showToast("warn", "请先选择 .svd 文件");
    return;
  }
  els.svdUploadBtn.disabled = true;
  els.svdImportStatus.className = "swd-notice warn";
  els.svdImportStatus.textContent = "正在解析 CMSIS-SVD 并注册芯片档案...";
  els.svdImportStatus.classList.remove("hidden");
  try {
    const form = new FormData();
    form.append("file", file);
    form.append("chip_id", els.svdChipIdInput.value.trim());
    const imported = await apiJson("/api/chips/import-svd", { method: "POST", body: form });
    els.svdImportStatus.className = "swd-notice ok";
    els.svdImportStatus.textContent = `已导入 ${imported.display_name} (${imported.peripheral_count} 外设 / ${imported.register_count} 寄存器 / ${imported.field_count} 位域)`;
    await loadChips();
    await selectChip(imported.chip_id, true);
  } catch (err) {
    els.svdImportStatus.className = "swd-notice err";
    els.svdImportStatus.textContent = `SVD 导入失败: ${err.message}`;
  } finally {
    els.svdUploadBtn.disabled = false;
  }
});

els.aiDiagnoseForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  await startStreamingDiagnosis();
});

els.toggleManualBtn.addEventListener("click", () => {
  els.manualAnalyzeBox.classList.toggle("hidden");
});

function showSwdNotice(kind, message) {
  els.swdNoticeBox.className = `swd-notice ${kind}`;
  els.swdNoticeBox.textContent = message;
  els.swdNoticeBox.classList.remove("hidden");
}

function renderDebugConfig(cfg) {
  state.debugConfig = cfg;
  const rows = [];
  const elfRow = el(
    "div",
    cfg.elf_exists ? "ok-txt" : "warn-txt",
    cfg.elf_exists ? `[OK] ELF: ${cfg.elf_path}` : "[--] ELF 未配置或文件不存在"
  );
  const a2lRow = el(
    "div",
    cfg.addr2line_resolved ? "ok-txt" : "warn-txt",
    cfg.addr2line_resolved ? `[OK] addr2line: ${cfg.addr2line_resolved}` : "[--] 未检测到 arm-none-eabi-addr2line"
  );
  const ocdRow = el(
    "div",
    cfg.openocd_resolved ? "ok-txt" : "warn-txt",
    cfg.openocd_resolved ? `[OK] OpenOCD: ${cfg.openocd_resolved}` : "[--] 未检测到 openocd"
  );
  rows.push(elfRow, a2lRow, ocdRow);
  els.debugCfgStatus.replaceChildren(...rows);

  els.debugElfPathInput.value = cfg.elf_path || "";
  els.debugAddr2lineInput.value = cfg.addr2line_path || "";
  els.debugOpenocdInput.value = cfg.openocd_path || "";
  els.debugInterfaceInput.value = cfg.openocd_interface || "interface/stlink.cfg";
  els.debugTargetInput.value = cfg.openocd_target || "";
}

async function loadDebugConfig() {
  try {
    const cfg = await apiJson("/api/debug/config");
    renderDebugConfig(cfg);
  } catch (err) {
    els.debugCfgStatus.textContent = `加载调试配置失败: ${err.message}`;
  }
}

async function symbolizeFault(fault, btn) {
  if (btn) btn.disabled = true;
  try {
    const updated = await apiJson(`/api/faults/${fault.fault_id}/symbolize`, { method: "POST" });
    mergeFaults([updated], false);
    const cnt = (updated.source_locations || []).length;
    if (cnt > 0) {
      showSwdNotice("ok", `已解析 ${updated.fault_id} 的 ${cnt} 处源码位置 (${updated.source_locations[0].short_file}:${updated.source_locations[0].line})`);
    } else {
      showSwdNotice("warn", `${updated.fault_id} 中未找到可映射的 Flash PC/LR 地址或 ELF 缺少调试符号(-g)`);
    }
  } catch (err) {
    els.debugConfigBox.classList.remove("hidden");
    showSwdNotice("warn", `源码定位提示: ${err.message}`);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function runSwdRead() {
  els.swdReadBtn.disabled = true;
  showSwdNotice("warn", "正在通过 OpenOCD SWD 连接目标芯片读取内核异常现场...");
  try {
    const resp = await apiJson("/api/debug/swd/read", {
      method: "POST",
      body: JSON.stringify({ chip_id: els.chipSelect.value, resume_after: true }),
    });
    if (!resp.ok) {
      showSwdNotice("err", `SWD 读取失败 (${resp.elapsed_ms}ms): ${resp.error || "请检查 ST-Link 接线与 OpenOCD 配置"}`);
      return;
    }
    if (resp.fault_detected && resp.fault) {
      mergeFaults([resp.fault], true);
      const srcCnt = (resp.fault.source_locations || []).length;
      const srcSuffix = srcCnt ? ` · 已定位 ${srcCnt} 处源码` : "";
      showSwdNotice(
        "ok",
        `已通过 SWD 捕获 ${resp.exception_name} (${resp.frame_method}, ${resp.elapsed_ms}ms)${srcSuffix}`
      );
    } else {
      showSwdNotice(
        "warn",
        `SWD 连接正常 (${resp.elapsed_ms}ms)：芯片当前未处于异常中 (${resp.exception_name || "Thread"}, PC=${resp.halt_pc_hex || "N/A"})`
      );
    }
  } catch (err) {
    showSwdNotice("err", `SWD 请求异常: ${err.message}`);
  } finally {
    els.swdReadBtn.disabled = false;
  }
}

els.toggleDebugCfgBtn.addEventListener("click", () => {
  els.debugConfigBox.classList.toggle("hidden");
});

els.swdReadBtn.addEventListener("click", runSwdRead);

els.saveDebugCfgBtn.addEventListener("click", async () => {
  try {
    const cfg = await apiJson("/api/debug/config", {
      method: "POST",
      body: JSON.stringify({
        elf_path: els.debugElfPathInput.value.trim(),
        addr2line_path: els.debugAddr2lineInput.value.trim(),
        openocd_path: els.debugOpenocdInput.value.trim(),
        openocd_interface: els.debugInterfaceInput.value.trim() || "interface/stlink.cfg",
        openocd_target: els.debugTargetInput.value.trim(),
      }),
    });
    renderDebugConfig(cfg);
    els.debugConfigBox.classList.add("hidden");
    showSwdNotice("ok", cfg.elf_exists ? `调试配置已保存，ELF 已就绪` : "调试配置已保存");
  } catch (err) {
    showSwdNotice("err", `保存调试配置失败: ${err.message}`);
  }
});

els.runManualAnalyzeBtn.addEventListener("click", async () => {
  const raw = els.manualDumpInput.value.trim();
  if (!raw) return;
  try {
    const fault = await apiJson("/api/faults/analyze", {
      method: "POST",
      body: JSON.stringify({ chip_id: els.chipSelect.value, raw_log: raw }),
    });
    mergeFaults([fault], true);
  } catch (err) {
    showToast("err", `解析失败: ${err.message}`);
  }
});

els.clearFaultsBtn.addEventListener("click", async () => {
  await apiJson("/api/faults/clear", { method: "POST" });
  state.faults = [];
  state.selectedFaultId = null;
  renderFaultTimeline();
});

els.ragSearchForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  await runRagSearch();
});

els.ragIngestBtn.addEventListener("click", async () => {
  const pdfPath = els.ragPdfPathInput.value.trim();
  if (!pdfPath) return;
  els.ragIngestBtn.disabled = true;
  els.ragManualInfo.textContent = "正在解析 PDF 并构建混合检索索引，请稍候...";
  try {
    await apiJson("/api/rag/ingest", {
      method: "POST",
      body: JSON.stringify({ chip_id: els.chipSelect.value, pdf_path: pdfPath }),
    });
    await refreshRagStatus();
  } catch (err) {
    showToast("err", `导入失败: ${err.message}`);
  } finally {
    els.ragIngestBtn.disabled = false;
  }
});

els.ragUploadBtn.addEventListener("click", async () => {
  const file = els.ragPdfFileInput.files?.[0];
  if (!file) {
    showToast("warn", "请先选择 PDF 文件");
    return;
  }
  els.ragUploadBtn.disabled = true;
  els.ragManualInfo.textContent = "正在上传并构建混合检索索引...";
  try {
    const form = new FormData();
    form.append("chip_id", els.chipSelect.value);
    form.append("file", file);
    await apiJson("/api/rag/ingest/upload", { method: "POST", body: form });
    await refreshRagStatus();
    showToast("ok", "芯片手册 PDF 已成功解析入库");
  } catch (err) {
    showToast("err", `上传失败: ${err.message}`);
  } finally {
    els.ragUploadBtn.disabled = false;
  }
});

els.copyAiReportBtn.addEventListener("click", () => {
  copyText(state.lastAiReportMarkdown, "已复制完整诊断报告 (Markdown)");
});

els.pdfZoomOutBtn.addEventListener("click", () => {
  state.modalZoom = Math.max(60, state.modalZoom - 20);
  applyPdfZoom();
});

els.pdfZoomResetBtn.addEventListener("click", () => {
  state.modalZoom = 100;
  applyPdfZoom();
});

els.pdfZoomInBtn.addEventListener("click", () => {
  state.modalZoom = Math.min(220, state.modalZoom + 20);
  applyPdfZoom();
});

els.pdfPrevBtn.addEventListener("click", () => {
  if (state.modalPage > 1) {
    state.modalPage -= 1;
    updatePdfModalView();
  }
});

els.pdfNextBtn.addEventListener("click", () => {
  if (state.modalPage < (state.modalMaxPage || 9999)) {
    state.modalPage += 1;
    updatePdfModalView();
  }
});

els.pdfCloseBtn.addEventListener("click", () => els.pdfModal.classList.add("hidden"));
els.pdfModal.addEventListener("click", (e) => {
  if (e.target === els.pdfModal) els.pdfModal.classList.add("hidden");
});

els.connectBtn.addEventListener("click", async () => {
  if (state.connected) {
    const t = await apiJson("/api/serial/disconnect", { method: "POST" });
    updateTelemetry(t);
    return;
  }
  const selectedOpt = els.portSelect.selectedOptions[0];
  const isVirtual = selectedOpt?.dataset.virtual === "true";
  const body = {
    mode: isVirtual ? "virtual" : "serial",
    port: els.portSelect.value,
    baudrate: Number(els.baudSelect.value),
    chip_id: els.chipSelect.value,
    sim_lines_per_sec: 120,
    sim_fault_interval_sec: 10.0,
  };
  try {
    const t = await apiJson("/api/serial/connect", {
      method: "POST",
      body: JSON.stringify(body),
    });
    updateTelemetry(t);
    showToast("ok", `已连接 ${t.port} (${t.mode.toUpperCase()})`);
  } catch (err) {
    showToast("err", `连接失败: ${err.message}`);
  }
});

els.burstBtn.addEventListener("click", async () => {
  try {
    await apiJson("/api/serial/simulator/burst", {
      method: "POST",
      body: JSON.stringify({ line_count: 5000, include_fault: true }),
    });
    showToast("ok", "已注入 5,000 行突发压测流");
  } catch (err) {
    showToast("err", err.message);
  }
});

els.refreshPortsBtn.addEventListener("click", loadPorts);
els.chipSelect.addEventListener("change", (e) => selectChip(e.target.value, true));
els.memSearch.addEventListener("input", renderMemoryMap);

els.filterInput.addEventListener("input", (e) => {
  state.filterQuery = e.target.value.trim().toLowerCase();
  renderAllEntries();
});

document.querySelectorAll(".pill[data-filter]").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".pill[data-filter]").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    state.filterMode = btn.dataset.filter;
    renderAllEntries();
  });
});

els.clearBtn.addEventListener("click", async () => {
  await apiJson("/api/logs/clear", { method: "POST" });
  state.entries = [];
  renderAllEntries();
});

async function sendTx(payload) {
  if (!payload) return;
  try {
    await apiJson("/api/serial/send", {
      method: "POST",
      body: JSON.stringify({
        payload,
        encoding: els.txEncoding.value,
        line_ending: els.txEnding.value,
      }),
    });
  } catch (err) {
    showToast("err", `发送失败: ${err.message}`);
  }
}

/* Resizable split pane */
(function setupWorkspaceResizer() {
  if (!els.workspaceResizer || !els.workspaceMain) return;
  try {
    const saved = Number(localStorage.getItem("mcu_inspector_width") || "0");
    if (saved >= 360 && saved <= 860) {
      els.workspaceMain.style.setProperty("--inspector-width", `${saved}px`);
    }
  } catch (_) {}

  let dragging = false;
  els.workspaceResizer.addEventListener("mousedown", (e) => {
    dragging = true;
    els.workspaceResizer.classList.add("dragging");
    document.body.style.userSelect = "none";
    document.body.style.cursor = "col-resize";
    e.preventDefault();
  });

  window.addEventListener("mousemove", (e) => {
    if (!dragging) return;
    const rect = els.workspaceMain.getBoundingClientRect();
    const maxW = Math.min(860, Math.floor(rect.width * 0.68));
    const width = Math.max(360, Math.min(maxW, Math.round(rect.right - e.clientX)));
    els.workspaceMain.style.setProperty("--inspector-width", `${width}px`);
  });

  window.addEventListener("mouseup", () => {
    if (!dragging) return;
    dragging = false;
    els.workspaceResizer.classList.remove("dragging");
    document.body.style.userSelect = "";
    document.body.style.cursor = "";
    const current = els.workspaceMain.style.getPropertyValue("--inspector-width").replace("px", "");
    try {
      if (current) localStorage.setItem("mcu_inspector_width", current);
    } catch (_) {}
  });
})();

/* Welcome empty-state quick launch actions */
els.welcomeDemoSerialBtn.addEventListener("click", async () => {
  const virtualOpt = Array.from(els.portSelect.options).find((o) => o.dataset.virtual === "true");
  if (virtualOpt) {
    els.portSelect.value = virtualOpt.value;
  }
  if (!state.connected) {
    els.connectBtn.click();
    setTimeout(() => {
      sendTx("TEST_BUSFAULT");
    }, 350);
  } else {
    await sendTx("TEST_BUSFAULT");
  }
});

els.welcomeDemoAuditBtn.addEventListener("click", async () => {
  switchSideTab("chip");
  await runPeripheralAudit("i2c1_busy_hang");
  showToast("ok", "已加载 I2C1 总线死锁仿真体检结果，可点击“AI 诊断外设”继续分析");
});

els.welcomePasteFaultBtn.addEventListener("click", () => {
  switchSideTab("faults");
  els.manualAnalyzeBox.classList.remove("hidden");
  els.manualDumpInput.focus();
});

/* Keyboard shortcuts: Esc / Left / Right for PDF modal, Ctrl+L to clear terminal */
window.addEventListener("keydown", (e) => {
  const modalOpen = !els.pdfModal.classList.contains("hidden");
  if (modalOpen) {
    if (e.key === "Escape") {
      els.pdfModal.classList.add("hidden");
    } else if (e.key === "ArrowLeft" && state.modalPage > 1) {
      state.modalPage -= 1;
      updatePdfModalView();
    } else if (e.key === "ArrowRight" && state.modalPage < (state.modalMaxPage || 9999)) {
      state.modalPage += 1;
      updatePdfModalView();
    }
    return;
  }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "l") {
    e.preventDefault();
    els.clearBtn.click();
  }
});

els.txForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const payload = els.txInput.value.trim();
  if (!payload) return;
  await sendTx(payload);
  els.txInput.value = "";
});

document.querySelectorAll(".btn-chip[data-cmd]").forEach((btn) => {
  btn.addEventListener("click", () => sendTx(btn.dataset.cmd));
});

(async function init() {
  await loadChips();
  await loadPorts();
  await loadLlmConfig();
  await loadDebugConfig();
  updateAiTargetBanner();
  const status = await apiJson("/api/serial/status");
  updateTelemetry(status);
  connectWs();
})();
