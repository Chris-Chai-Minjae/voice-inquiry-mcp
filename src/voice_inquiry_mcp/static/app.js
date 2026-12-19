(function () {
  "use strict";

  const DTMF_KEYS = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "*", "0", "#"];
  let activeCallId = null;
  let bearerToken = null;
  const recentCalls = [];

  const el = {
    startForm: document.getElementById("start-form"),
    itemInput: document.getElementById("item-input"),
    callerLang: document.getElementById("caller-lang"),
    calleeLang: document.getElementById("callee-lang"),
    personaSelect: document.getElementById("persona-select"),
    scenarioSelect: document.getElementById("scenario-select"),
    initWhisper: document.getElementById("init-whisper"),
    formError: document.getElementById("form-error"),
    connBadge: document.getElementById("conn-badge"),
    callCount: document.getElementById("call-count"),
    recentList: document.getElementById("recent-list"),
    callMeta: document.getElementById("call-meta"),
    phaseBadge: document.getElementById("phase-badge"),
    cancelBtn: document.getElementById("cancel-btn"),
    ivrStepper: document.getElementById("ivr-stepper"),
    transcriptList: document.getElementById("transcript-list"),
    translatedInline: document.getElementById("translated-inline"),
    whisperForm: document.getElementById("whisper-form"),
    whisperInput: document.getElementById("whisper-input"),
    whisperBtn: document.getElementById("whisper-btn"),
    whisperList: document.getElementById("whisper-list"),
    dtmfKeypad: document.getElementById("dtmf-keypad"),
    etiquetteBadge: document.getElementById("etiquette-badge"),
    statusBadge: document.getElementById("status-badge"),
    evidenceQuote: document.getElementById("evidence-quote"),
    translatedQuote: document.getElementById("translated-quote"),
    receiptJsonLink: document.getElementById("receipt-json-link"),
    callJsonLink: document.getElementById("call-json-link"),
    confidenceLabel: document.getElementById("confidence-label"),
    smsPreview: document.getElementById("sms-preview"),
  };

  function clearChildren(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function showError(message) {
    if (!message) {
      el.formError.hidden = true;
      el.formError.textContent = "";
      return;
    }
    el.formError.textContent = message;
    el.formError.hidden = false;
  }

  function setStatusPill(node, label, variant) {
    node.textContent = label;
    node.className = "pill " + variant;
  }

  async function apiFetch(url, options) {
    const headers = Object.assign({ "Content-Type": "application/json" }, (options && options.headers) || {});
    if (bearerToken) {
      headers.Authorization = "Bearer " + bearerToken;
    }
    let resp = await fetch(url, Object.assign({}, options, { headers }));
    if (resp.status === 401) {
      const entered = window.prompt("Enter console Bearer token:");
      if (entered) {
        bearerToken = entered.trim();
        headers.Authorization = "Bearer " + bearerToken;
        resp = await fetch(url, Object.assign({}, options, { headers }));
      }
    }
    const data = await resp.json().catch(function () { return {}; });
    if (!resp.ok) {
      throw new Error(data.error || ("HTTP " + resp.status));
    }
    return data;
  }

  function buildKeypad() {
    clearChildren(el.dtmfKeypad);
    DTMF_KEYS.forEach(function (digit) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "key-btn";
      btn.textContent = digit;
      btn.disabled = true;
      btn.dataset.digit = digit;
      btn.addEventListener("click", function () {
        sendDtmf(digit);
      });
      el.dtmfKeypad.appendChild(btn);
    });
  }

  function setControlsEnabled(enabled) {
    el.whisperInput.disabled = !enabled;
    el.whisperBtn.disabled = !enabled;
    el.cancelBtn.disabled = !enabled;
    const keys = el.dtmfKeypad.querySelectorAll("button");
    keys.forEach(function (btn) {
      btn.disabled = !enabled;
    });
  }

  function renderRecentList() {
    el.callCount.textContent = String(recentCalls.length);
    clearChildren(el.recentList);
    if (!recentCalls.length) {
      const li = document.createElement("li");
      li.className = "empty-state";
      li.textContent = "No sandbox calls yet.";
      el.recentList.appendChild(li);
      return;
    }
    recentCalls.forEach(function (call) {
      const li = document.createElement("li");
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "recent-item" + (call.call_id === activeCallId ? " active" : "");

      const title = document.createElement("span");
      title.textContent = (call.item || call.call_id) + " [" + (call.lang || "") + "]";

      const badge = document.createElement("span");
      const st = String(call.status || "").toUpperCase();
      const variant = st === "CONFIRMED" ? "pill-ok" : st === "DENIED" ? "pill-err" : "pill-warn";
      setStatusPill(badge, st || "—", variant);

      btn.appendChild(title);
      btn.appendChild(badge);
      btn.addEventListener("click", function () {
        activeCallId = call.call_id;
        renderCall(call);
        renderRecentList();
      });
      li.appendChild(btn);
      el.recentList.appendChild(li);
    });
  }

  function upsertRecent(call) {
    const idx = recentCalls.findIndex(function (c) { return c.call_id === call.call_id; });
    if (idx >= 0) {
      recentCalls[idx] = call;
    } else {
      recentCalls.unshift(call);
    }
    renderRecentList();
  }

  function renderCall(call) {
    activeCallId = call.call_id;
    setControlsEnabled(!call.cancelled);

    el.callMeta.textContent =
      call.call_id + " · " + (call.target_name || "Demo Store") + " (" + (call.target_number || "") + ") · " + (call.lang || "") + " · persona: " + (call.persona || "personal");

    const phase = String(call.phase || "DONE").toUpperCase();
    setStatusPill(el.phaseBadge, phase, phase === "HOLD" ? "pill-warn" : phase === "DONE" ? "pill-ok" : "pill-phase");

    // IVR stepper
    clearChildren(el.ivrStepper);
    const steps = Array.isArray(call.ivr_path) ? call.ivr_path : [];
    if (!steps.length) {
      const span = document.createElement("span");
      span.className = "muted";
      span.textContent = "—";
      el.ivrStepper.appendChild(span);
    } else {
      steps.forEach(function (step, index) {
        if (index > 0) {
          const arrow = document.createElement("span");
          arrow.className = "step-arrow";
          arrow.textContent = "→";
          el.ivrStepper.appendChild(arrow);
        }
        const chip = document.createElement("span");
        chip.className = "step-chip";
        chip.textContent = String(step.digit_sent || "");
        chip.title = String(step.reason || "");
        el.ivrStepper.appendChild(chip);
      });
    }

    // Transcript
    clearChildren(el.transcriptList);
    const turns = Array.isArray(call.transcript) ? call.transcript : [];
    if (!turns.length) {
      const li = document.createElement("li");
      li.className = "empty-state";
      li.textContent = call.error || "No transcript turns.";
      el.transcriptList.appendChild(li);
    } else {
      turns.forEach(function (turn) {
        const li = document.createElement("li");
        const speaker = String(turn.speaker || "system");
        li.className = "turn-item turn-" + speaker;

        const sp = document.createElement("span");
        sp.className = "turn-speaker";
        sp.textContent = speaker;

        const body = document.createElement("span");
        body.textContent = String(turn.text || "");

        li.appendChild(sp);
        li.appendChild(body);
        el.transcriptList.appendChild(li);
      });
    }
    el.translatedInline.textContent = call.translated_quote ? "Translated: " + call.translated_quote : "";

    // Whispers
    clearChildren(el.whisperList);
    const whispers = Array.isArray(call.whisper_queue) ? call.whisper_queue : [];
    if (!whispers.length) {
      const li = document.createElement("li");
      li.className = "empty-state";
      li.textContent = "No whispers queued.";
      el.whisperList.appendChild(li);
    } else {
      whispers.forEach(function (w) {
        const li = document.createElement("li");
        li.className = "whisper-item";
        const text = document.createElement("span");
        text.textContent = String(w.instruction || "");
        const st = document.createElement("span");
        setStatusPill(st, String(w.status || "queued"), w.status === "consumed" ? "pill-ok" : "pill-warn");
        li.appendChild(text);
        li.appendChild(st);
        el.whisperList.appendChild(li);
      });
    }

    // Proof receipt
    if (call.etiquette_verified) {
      setStatusPill(el.etiquetteBadge, "Etiquette Verified ✓", "pill-ok");
    } else {
      setStatusPill(el.etiquetteBadge, "Etiquette " + String(call.etiquette_state || "pending"), "pill-warn");
    }

    const statusUpper = String(call.status || "uncertain").toUpperCase();
    const statusVariant = statusUpper === "CONFIRMED" ? "pill-ok" : statusUpper === "DENIED" ? "pill-err" : "pill-warn";
    setStatusPill(el.statusBadge, statusUpper, statusVariant);

    el.evidenceQuote.textContent = call.evidence_quote || "—";
    el.translatedQuote.textContent = call.translated_quote || "—";
    if (call.receipt_url) {
      el.receiptJsonLink.href = call.receipt_url;
      el.receiptJsonLink.hidden = false;
    } else {
      el.receiptJsonLink.hidden = true;
    }
    if (call.json_url) {
      el.callJsonLink.href = call.json_url;
      el.callJsonLink.hidden = false;
    } else {
      el.callJsonLink.hidden = true;
    }
    const conf = typeof call.confidence === "number" ? Math.round(call.confidence * 100) + "%" : "—";
    el.confidenceLabel.textContent = "Confidence: " + conf;
    el.smsPreview.textContent = call.sms_receipt || "—";
  }

  async function startCall(evt) {
    evt.preventDefault();
    showError("");
    const payload = {
      item: el.itemInput.value.trim(),
      caller_lang: el.callerLang.value,
      callee_lang: el.calleeLang.value,
      persona: el.personaSelect.value,
      scenario: el.scenarioSelect.value,
      whisper_instruction: el.initWhisper.value.trim(),
    };
    try {
      setStatusPill(el.connBadge, "Running…", "pill-warn");
      const call = await apiFetch("/api/calls/start", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      upsertRecent(call);
      renderCall(call);
      setStatusPill(el.connBadge, "Connected", "pill-ok");
    } catch (err) {
      showError(err.message);
      setStatusPill(el.connBadge, "Error", "pill-err");
    }
  }

  async function sendWhisper(evt) {
    evt.preventDefault();
    if (!activeCallId) return;
    const instruction = el.whisperInput.value.trim();
    if (!instruction) return;
    showError("");
    try {
      const data = await apiFetch("/api/calls/" + encodeURIComponent(activeCallId) + "/whisper", {
        method: "POST",
        body: JSON.stringify({ instruction: instruction }),
      });
      el.whisperInput.value = "";
      if (data.call) {
        upsertRecent(data.call);
        renderCall(data.call);
      }
    } catch (err) {
      showError(err.message);
    }
  }

  async function sendDtmf(digit) {
    if (!activeCallId) return;
    showError("");
    try {
      const data = await apiFetch("/api/calls/" + encodeURIComponent(activeCallId) + "/dtmf", {
        method: "POST",
        body: JSON.stringify({ digit: digit, reason: "Operator keypad" }),
      });
      if (data.call) {
        upsertRecent(data.call);
        renderCall(data.call);
      }
    } catch (err) {
      showError(err.message);
    }
  }

  async function cancelCall() {
    if (!activeCallId) return;
    showError("");
    try {
      const data = await apiFetch("/api/calls/" + encodeURIComponent(activeCallId) + "/cancel", {
        method: "POST",
        body: JSON.stringify({}),
      });
      if (data.call) {
        upsertRecent(data.call);
        renderCall(data.call);
      }
    } catch (err) {
      showError(err.message);
    }
  }

  buildKeypad();
  el.startForm.addEventListener("submit", startCall);
  el.whisperForm.addEventListener("submit", sendWhisper);
  el.cancelBtn.addEventListener("click", cancelCall);

  apiFetch("/api/calls", { method: "GET" })
    .then(function (data) {
      const calls = Array.isArray(data.calls) ? data.calls : [];
      calls.forEach(function (c) { recentCalls.push(c); });
      renderRecentList();
      if (calls.length) {
        renderCall(calls[0]);
      }
      setStatusPill(el.connBadge, "Connected", "pill-ok");
    })
    .catch(function () {
      setStatusPill(el.connBadge, "Auth required", "pill-warn");
    });
})();
