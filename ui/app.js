/* Komi v0.1.0 — vanilla JavaScript interface and pywebview bridge client. */

"use strict";

(() => {
  const POPULAR_LANGUAGES = ["pl", "en", "ja", "de", "fr", "es", "it"];
  const STATUS_LABELS = {
    pending: "Ready",
    converting: "Converting",
    verifying: "Verifying",
    completed: "Completed",
    failed: "Failed",
    skipped: "Skipped",
    cancelled: "Cancelled",
  };
  const STATUS_ICONS = {
    pending: null,
    converting: "loader-circle",
    verifying: "loader-circle",
    completed: "circle-check",
    failed: "circle-x",
    skipped: "circle-minus",
    cancelled: "circle-slash",
  };
  const STAGE_LABELS = {
    starting: "Preparing",
    converting: "Converting",
    verifying: "Verifying",
    completed: "Finishing",
    skipped: "Skipping",
    failed: "Stopping",
    cancelled: "Cancelling",
  };
  const STAGE_STATUS = {
    starting: "converting",
    converting: "converting",
    verifying: "verifying",
    completed: "completed",
    skipped: "skipped",
    failed: "failed",
    cancelled: "cancelled",
  };
  const NOTICE_ICONS = {
    success: "circle-check",
    warning: "info",
    error: "circle-x",
    info: "info",
  };
  const ICON_NAMES = new Set([
    "settings",
    "folder-plus",
    "folders",
    "folder-open",
    "trash",
    "x",
    "grip-vertical",
    "rotate-ccw",
    "circle-check",
    "circle-x",
    "circle-minus",
    "circle-slash",
    "loader-circle",
    "image",
    "info",
    "moon",
    "sun",
    "monitor",
    "chevron-down",
  ]);

  let state = null;
  let eventCursor = 0;
  let pollTimer = null;
  let pollInFlight = false;
  let pollFailures = 0;
  let pollFailureNotified = false;
  let mutationChain = Promise.resolve();
  let latestImport = null;
  let latestProgress = null;
  let localStartVolumeError = null;
  const touchedFields = new Set();
  let customLanguageMode = false;
  let languageModeInitialized = false;
  let draggedId = null;
  let dropTarget = null;
  let externalDragDepth = 0;
  let booted = false;
  let exitInProgress = false;

  function $(id) {
    return document.getElementById(id);
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function createIcon(name, extraClass) {
    const node = el("span", `icon icon-${name}${extraClass ? ` ${extraClass}` : ""}`);
    node.setAttribute("aria-hidden", "true");
    return node;
  }

  function debounce(callback, delay) {
    let timer = null;
    const wrapped = () => {
      clearTimeout(timer);
      timer = setTimeout(callback, delay);
    };
    wrapped.cancel = () => {
      clearTimeout(timer);
      timer = null;
    };
    return wrapped;
  }

  function formatCount(value) {
    return Number(value).toLocaleString("en-US");
  }

  function pluralize(count, singular, plural) {
    return count === 1 ? singular : (plural || `${singular}s`);
  }

  function formatBytes(bytes) {
    const value = Math.max(0, Number(bytes) || 0);
    if (value < 1024) return `${Math.round(value)} B`;
    const units = ["KB", "MB", "GB", "TB"];
    let scaled = value;
    let index = -1;
    do {
      scaled /= 1024;
      index += 1;
    } while (scaled >= 1024 && index < units.length - 1);
    const digits = scaled >= 100 ? 0 : scaled >= 10 ? 1 : 2;
    return `${scaled.toFixed(digits)} ${units[index]}`;
  }

  function formatDuration(seconds) {
    const value = Math.max(0, Number(seconds) || 0);
    if (value < 60) return `${value.toFixed(2)} s`;
    const whole = Math.round(value);
    return `${Math.floor(whole / 60)}m ${whole % 60}s`;
  }

  function parsePositiveInteger(raw) {
    const text = String(raw).trim();
    if (!/^[0-9]+$/.test(text)) return null;
    const number = Number(text);
    return Number.isSafeInteger(number) && number >= 1 ? number : null;
  }

  function isStateObject(value) {
    return Boolean(
      value &&
        typeof value === "object" &&
        typeof value.version === "number" &&
        Array.isArray(value.queue) &&
        value.settings &&
        value.validation
    );
  }

  function isBusy() {
    return Boolean(state && (state.importing || state.converting));
  }

  function findQueueEntry(id) {
    if (!state) return null;
    return state.queue.find((entry) => entry.id === id) || null;
  }

  function findRow(id) {
    for (const row of Array.from($("volume-list").children)) {
      if (row.dataset.id === id) return row;
    }
    return null;
  }

  function bridgeReady() {
    return Boolean(window.pywebview && window.pywebview.api);
  }

  function callApi(name, ...args) {
    if (!bridgeReady() || typeof window.pywebview.api[name] !== "function") {
      return Promise.reject(new Error("The Komi bridge is not ready."));
    }
    return window.pywebview.api[name](...args);
  }

  function handleBridgeError(error, actionName) {
    console.error(`Komi bridge error while calling ${actionName}`, error);
    showToast("error", "Komi could not complete that action. Check the log for details.");
  }

  function enqueueApi(name, ...args) {
    const invoked = mutationChain.then(() => callApi(name, ...args));
    mutationChain = invoked
      .then((result) => {
        if (isStateObject(result)) applyState(result);
        return result;
      })
      .catch((error) => {
        handleBridgeError(error, name);
        return null;
      });
    return mutationChain;
  }

  function handleBridgeEvent(event) {
    if (!event || typeof event !== "object") return;
    if (event.kind === "notice") {
      showToast(event.tone || "info", event.message || "");
      return;
    }
    if (event.kind === "close_requested") {
      showExitDialog();
      return;
    }
    if (event.kind === "import_started") {
      latestImport = null;
      renderImportBanner();
      return;
    }
    if (event.kind === "import_progress") {
      latestImport = {
        processed: Number(event.processed) || 0,
        total: Number(event.total) || 0,
        current: typeof event.current === "string" ? event.current : "",
        added: Number(event.added) || 0,
      };
      renderImportBanner();
      return;
    }
    if (event.kind === "progress") {
      latestProgress = event;
      if (state && state.converting) {
        updateRowFromProgress(event);
        renderProgress(event);
      }
    }
  }

  function applyState(nextState) {
    if (!isStateObject(nextState)) return;
    if (state && nextState.version < state.version) return;
    const previous = state;
    const wasConverting = Boolean(previous && previous.converting);
    const wasImporting = Boolean(previous && previous.importing);
    state = nextState;

    if (!languageModeInitialized) {
      customLanguageMode = !POPULAR_LANGUAGES.includes(state.settings.language);
      languageModeInitialized = true;
    }
    if (state.converting && !wasConverting) latestProgress = null;
    if (state.importing && !wasImporting) latestImport = null;
    if (!state.converting && wasConverting) latestProgress = null;

    applyTheme();
    syncFormControls();
    renderQueue();
    renderValidation();
    updateBusyStates();
    renderImportBanner();
    renderConversionArea();
    renderResultBanner();
    renderSummary();
    $("app").setAttribute("aria-busy", "false");

    if ($("exit-dialog").open && !state.importing && !state.converting) {
      $("exit-dialog").close();
    }
    if (state.importing || state.converting) schedulePoll(20);
  }

  function resolveTheme(theme) {
    if (theme === "system") {
      return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
    }
    return theme === "light" ? "light" : "dark";
  }

  function applyTheme() {
    const preference = state ? state.settings.theme : "dark";
    document.documentElement.dataset.theme = resolveTheme(preference);
  }

  function syncTextValue(element, value) {
    if (document.activeElement !== element) element.value = value || "";
  }

  function setRadioGroup(name, value) {
    for (const radio of document.querySelectorAll(`input[name="${name}"]`)) {
      radio.checked = radio.value === value;
    }
  }

  function syncFormControls() {
    if (!state) return;
    const settings = state.settings;
    syncTextValue($("series"), settings.series);
    syncTextValue($("author"), settings.author);
    syncTextValue($("title-template"), settings.title_template);
    syncTextValue($("output-directory"), settings.output_directory);
    $("output-directory").title = settings.output_directory || "";
    // Keep an invalid, locally edited starting volume visible until it is fixed.
    if (!localStartVolumeError) {
      syncTextValue($("start-volume"), String(settings.start_volume));
    }
    syncTextValue($("language-custom"), settings.language);

    if (customLanguageMode) {
      $("language-select").value = "custom";
      $("language-custom").hidden = false;
    } else {
      $("language-select").value = settings.language;
      $("language-custom").hidden = true;
    }

    setRadioGroup("direction", settings.direction);
    setRadioGroup("output-format", settings.output_format);
    setRadioGroup("theme", settings.theme);
    $("verify-toggle").checked = Boolean(settings.verify);
    $("open-output-toggle").checked = Boolean(settings.open_output_after);
    $("format-note").textContent =
      settings.output_format === "kepub"
        ? "KEPUB embeds title, author, language, series and reading direction in the book."
        : "CBZ stores images only. Title is used for the filename; author, language, series and direction are not embedded.";
  }

  function setFieldError(elementId, message) {
    const input = $(elementId);
    const error = $(`${elementId}-error`);
    if (!input || !error) return;
    if (message) {
      error.textContent = message;
      error.hidden = false;
      input.setAttribute("aria-invalid", "true");
    } else {
      error.textContent = "";
      error.hidden = true;
      input.removeAttribute("aria-invalid");
    }
  }

  function renderValidation() {
    if (!state) return;
    const validation = state.validation;
    const showRequiredErrors = state.queue.length > 0;
    setFieldError(
      "series",
      showRequiredErrors || touchedFields.has("series") ? validation.series_error : null
    );
    setFieldError(
      "author",
      showRequiredErrors || touchedFields.has("author") ? validation.author_error : null
    );
    setFieldError(
      "language-custom",
      showRequiredErrors || touchedFields.has("language-custom")
        ? validation.language_error
        : null
    );
    setFieldError(
      "title-template",
      showRequiredErrors || touchedFields.has("title-template")
        ? validation.title_template_error
        : null
    );
    setFieldError(
      "output-directory",
      showRequiredErrors || touchedFields.has("output-directory")
        ? validation.output_directory_error
        : null
    );
    setFieldError("start-volume", localStartVolumeError);
    $("language-select").setAttribute(
      "aria-invalid",
      validation.language_error ? "true" : "false"
    );
    if (!validation.language_error) $("language-select").removeAttribute("aria-invalid");

    const preview = $("title-preview");
    if (validation.title_preview) {
      preview.textContent = validation.title_preview;
      preview.classList.remove("is-empty");
      preview.title = validation.title_preview;
    } else {
      preview.textContent = validation.title_preview_error || "Preview unavailable";
      preview.classList.add("is-empty");
      preview.title = validation.title_preview_error || "";
    }

    const blocking = validation.blocking || [];
    const hint = $("convert-hint");
    const hintText = localStartVolumeError || (blocking.length > 0 ? blocking[0] : "");
    const showHint = Boolean(hintText) && state.queue.length > 0;
    hint.hidden = !showHint;
    hint.textContent = showHint ? hintText : "";
    hint.title = showHint ? blocking.join("\n") : "";
    $("convert-button").disabled =
      !validation.can_convert || Boolean(localStartVolumeError);
  }

  function updateBusyStates() {
    const busy = !state || state.importing || state.converting;
    const dataActions = document.querySelectorAll('[data-action="add-volumes"], [data-action="import-series"]');
    for (const button of dataActions) button.disabled = busy;
    $("clear-all").disabled = busy || !state || state.queue.length === 0;
    $("reset-numbering").disabled = busy;
    $("conversion-fields").disabled = busy;
    $("open-app-settings").disabled = !state;
    $("browse-output").disabled = busy;
  }

  function captureQueueFocus() {
    const active = document.activeElement;
    if (!active || !$("volume-list").contains(active)) return null;
    const row = active.closest(".volume-row");
    if (!row) return null;
    let selector = null;
    for (const candidate of [".volume-number", ".drag-handle", ".row-remove", ".book-message"]) {
      if (active.matches(candidate)) {
        selector = candidate;
        break;
      }
    }
    return selector ? { id: row.dataset.id, selector } : null;
  }

  function restoreQueueFocus(focus) {
    if (!focus) return;
    const row = findRow(focus.id);
    const target = row ? row.querySelector(focus.selector) : null;
    if (target && !target.disabled) target.focus({ preventScroll: true });
  }

  function renderQueue() {
    if (!state) return;
    const empty = state.queue.length === 0;
    $("empty-state").hidden = !empty;
    $("queue-view").hidden = empty;
    $("volume-count").textContent = `${formatCount(state.queue.length)} ${pluralize(
      state.queue.length,
      "volume"
    )}`;
    $("numbering-note").hidden = !state.queue.some((entry) => entry.is_manual);

    const list = $("volume-list");
    const previousScroll = list.scrollTop;
    const focus = captureQueueFocus();
    const busy = isBusy();
    const fragment = document.createDocumentFragment();
    state.queue.forEach((entry, index) => {
      fragment.appendChild(createVolumeRow(entry, index, busy));
    });
    list.replaceChildren(fragment);
    list.scrollTop = previousScroll;
    restoreQueueFocus(focus);
  }

  function createStatusElement(status, message) {
    const safeStatus = Object.prototype.hasOwnProperty.call(STATUS_ICONS, status)
      ? status
      : "pending";
    const label = STATUS_LABELS[safeStatus] || "Ready";
    const wrap = el("span", `row-status status-${safeStatus}`);
    if (safeStatus === "pending") {
      wrap.appendChild(el("span", "status-pending-dot"));
    } else {
      wrap.appendChild(
        createIcon(
          STATUS_ICONS[safeStatus] || "info",
          safeStatus === "converting" || safeStatus === "verifying" ? "icon-spin" : ""
        )
      );
    }
    wrap.appendChild(el("span", "", label));
    if (message) wrap.title = message;
    return wrap;
  }

  function createVolumeRow(entry, index, busy) {
    const row = el("div", "volume-row");
    row.dataset.id = entry.id;
    row.setAttribute("role", "listitem");

    const handle = el("button", "drag-handle");
    handle.type = "button";
    handle.disabled = busy;
    handle.draggable = !busy;
    handle.title = "Drag to reorder. Alt+Up or Alt+Down moves this volume from the keyboard.";
    handle.setAttribute(
      "aria-label",
      `Reorder ${entry.title || entry.folder_name}. Drag, or press Alt+Up or Alt+Down.`
    );
    handle.appendChild(createIcon("grip-vertical"));

    const numberField = el("div", "number-field");
    const hash = el("span", "number-hash", "#");
    hash.setAttribute("aria-hidden", "true");
    const numberInput = el("input", `volume-number${entry.is_manual ? " is-manual" : ""}`);
    numberInput.type = "number";
    numberInput.min = "1";
    numberInput.step = "1";
    numberInput.inputMode = "numeric";
    numberInput.value = String(entry.number);
    numberInput.disabled = busy;
    numberInput.autocomplete = "off";
    numberInput.setAttribute("aria-label", `Volume number for ${entry.title || entry.folder_name}`);
    numberInput.title = entry.is_manual
      ? `Manually set. It stays fixed when you reorder. Automatic value for this row: ${entry.auto_number}. Use "Use automatic numbering" to clear manual numbers.`
      : `Automatic numbering · ${entry.number}`;
    numberField.append(hash, numberInput);

    const thumb = el("div", "thumb");
    thumb.title = `First page of ${entry.folder_name}`;
    if (entry.thumbnail) {
      const image = el("img");
      image.src = entry.thumbnail;
      image.alt = "";
      image.draggable = false;
      thumb.appendChild(image);
    } else {
      thumb.appendChild(createIcon("image"));
      thumb.setAttribute("role", "img");
      thumb.setAttribute("aria-label", "No cover preview available");
    }

    const info = el("div", "book-info");
    let placeholder = "Title unavailable";
    if (state.validation.title_template_error) {
      placeholder = "Fix the title template";
    } else if (!entry.title) {
      placeholder = "Title appears when the series is set";
    }
    const title = el(
      "div",
      `book-title${entry.title ? "" : " is-placeholder"}`,
      entry.title || placeholder
    );
    title.title = entry.title || placeholder;

    const subline = el("div", "book-subline");
    const source = el("span", "book-source", entry.folder_name);
    source.title = entry.directory;
    source.setAttribute("dir", "auto");
    const pages = el(
      "span",
      "book-meta",
      `${formatCount(entry.pages)} ${pluralize(entry.pages, "page")}`
    );
    const size = el("span", "book-meta", formatBytes(entry.input_bytes));
    const dotOne = el("span", "meta-dot", "·");
    const dotTwo = el("span", "meta-dot", "·");
    dotOne.setAttribute("aria-hidden", "true");
    dotTwo.setAttribute("aria-hidden", "true");
    subline.append(source, dotOne, pages, dotTwo, size);
    info.append(title, subline);
    if (entry.status === "failed" && entry.message) {
      const message = el("button", "book-message", entry.message);
      message.type = "button";
      message.title = "Show the full error message";
      message.setAttribute("aria-label", `Show error for ${entry.folder_name}`);
      info.appendChild(message);
    }

    const status = createStatusElement(entry.status, entry.message);

    const remove = el("button", "row-remove");
    remove.type = "button";
    remove.disabled = busy;
    remove.title = "Remove from queue";
    remove.setAttribute("aria-label", `Remove ${entry.folder_name} from the queue`);
    remove.appendChild(createIcon("x"));

    row.append(handle, numberField, thumb, info, status, remove);
    return row;
  }

  function renderSummary() {
    if (!state) return;
    const summary = state.summary;
    $("queue-summary").textContent =
      summary.volumes === 0
        ? "No volumes loaded"
        : `${formatCount(summary.volumes)} ${pluralize(
            summary.volumes,
            "volume"
          )} · ${formatCount(summary.pages)} ${pluralize(
            summary.pages,
            "page"
          )} · ${formatBytes(summary.input_bytes)}`;
  }

  function renderImportBanner() {
    const banner = $("import-banner");
    if (!state || !state.importing) {
      banner.hidden = true;
      return;
    }
    banner.hidden = false;
    let text = "Inspecting selected folders…";
    if (latestImport) {
      if (latestImport.total === 0) {
        text = "Checking selected folders…";
      } else if (latestImport.processed < latestImport.total) {
        const next = latestImport.processed + 1;
        const name = latestImport.current ? ` (${latestImport.current})` : "";
        text = `Scanning folder ${next} of ${latestImport.total}${name}… ${latestImport.added} ${pluralize(
          latestImport.added,
          "volume"
        )} added`;
      } else {
        text = `Finishing import… ${latestImport.added} ${pluralize(
          latestImport.added,
          "volume"
        )} added`;
      }
    }
    $("import-text").textContent = text;
  }

  function renderConversionArea() {
    const converting = Boolean(state && state.converting);
    $("action-bar").hidden = converting;
    $("conversion-panel").hidden = !converting;
    $("result-banner").hidden = true;
    if (converting) {
      if (latestProgress) renderProgress(latestProgress);
      else renderProgressPlaceholder();
    }
  }

  function renderProgressPlaceholder() {
    if (!state) return;
    const first = state.queue[0];
    $("progress-title").textContent = first
      ? first.title || "Preparing conversion"
      : "Preparing conversion";
    $("progress-volume").textContent = `Volume 1 of ${state.queue.length}`;
    $("progress-operation").textContent = "Preparing";
    $("progress-pages").textContent = "";
    document.querySelector(".progress-dot").hidden = true;
    $("progress-percent").textContent = "0%";
    $("progress-fill").style.width = "0%";
    $("progress-track").setAttribute("aria-valuenow", "0");
    setCancelButton(false);
  }

  function setCancelButton(cancelling) {
    const button = $("cancel-button");
    button.disabled = Boolean(cancelling);
    button.textContent = cancelling ? "Cancelling…" : "Cancel";
  }

  function renderProgress(event) {
    if (!state || !state.converting) return;
    $("progress-title").textContent = event.title || "Preparing conversion";
    $("progress-volume").textContent = `Volume ${event.volume_index} of ${event.volume_total}`;
    $("progress-operation").textContent = STAGE_LABELS[event.stage] || "Converting";
    let pages = "";
    if (event.total_pages > 0) {
      if (event.stage === "completed") {
        pages = `${formatCount(event.total_pages)} ${pluralize(event.total_pages, "page")}`;
      } else if (event.stage === "failed" || event.stage === "skipped") {
        pages = event.stage === "failed" ? "Volume failed" : "Already present";
      } else {
        pages = `${event.stage === "verifying" ? "Verifying" : "Page"} ${formatCount(
          event.current_page
        )} of ${formatCount(event.total_pages)}`;
      }
    } else if (event.stage === "starting") {
      pages = "Checking the folder";
    }
    $("progress-pages").textContent = pages;
    document.querySelector(".progress-dot").hidden = !pages;
    const percent = Math.max(0, Math.min(100, Math.round(Number(event.overall_percent) || 0)));
    $("progress-percent").textContent = `${percent}%`;
    const overall = Math.max(0, Math.min(100, (Number(event.overall_fraction) || 0) * 100));
    $("progress-fill").style.width = `${overall}%`;
    $("progress-track").setAttribute("aria-valuenow", String(percent));
    setCancelButton(Boolean((state && state.cancelling) || event.cancelling));
  }

  function updateRowFromProgress(event) {
    if (!state) return;
    const entry = findQueueEntry(event.volume_id);
    if (!entry) return;
    const status = STAGE_STATUS[event.stage] || "converting";
    entry.status = status;
    const row = findRow(event.volume_id);
    if (!row) return;
    const oldStatus = row.querySelector(".row-status");
    if (oldStatus) oldStatus.replaceWith(createStatusElement(status, entry.message));
  }

  function renderResultBanner() {
    const banner = $("result-banner");
    if (!state || !state.report || state.converting) {
      banner.hidden = true;
      return;
    }
    const report = state.report;
    let iconName = "circle-check";
    let variant = "";
    if (report.outcome === "cancelled") {
      iconName = "circle-slash";
      variant = "result-cancelled";
    } else if (report.outcome === "error" || report.failed > 0) {
      iconName = "circle-x";
      variant = "result-error";
    } else if (report.converted === 0 && report.skipped > 0) {
      iconName = "circle-minus";
      variant = "result-skipped";
    }
    $("result-icon").className = `icon icon-${iconName} result-icon`;
    banner.classList.toggle("result-error", variant === "result-error");
    banner.classList.toggle("result-cancelled", variant === "result-cancelled");
    banner.classList.toggle("result-skipped", variant === "result-skipped");
    const parts = [];
    if (report.outcome === "cancelled") parts.push("Conversion cancelled");
    if (report.outcome === "error") parts.push("Conversion stopped");
    parts.push(`Converted ${formatCount(report.converted)}`);
    parts.push(`Failed ${formatCount(report.failed)}`);
    parts.push(`Skipped ${formatCount(report.skipped)}`);
    if (report.cancelled) parts.push(`Cancelled ${formatCount(report.cancelled)}`);
    $("result-text").textContent = parts.join(" · ");
    $("result-detail").textContent = `${formatDuration(report.total_seconds)} · ${formatBytes(
      report.total_output_bytes
    )} written`;
    $("result-open-folder").hidden = !report.output_directory;
    banner.hidden = false;
  }

  function schedulePoll(delay) {
    clearTimeout(pollTimer);
    const wait = typeof delay === "number" ? delay : state && (state.importing || state.converting) ? 110 : 380;
    pollTimer = setTimeout(pollEvents, wait);
  }

  async function pollEvents() {
    if (pollInFlight) {
      schedulePoll(80);
      return;
    }
    if (!state) {
      schedulePoll(200);
      return;
    }
    pollInFlight = true;
    try {
      const response = await callApi("poll_events", eventCursor, state.version);
      if (response && typeof response.cursor === "number") {
        if (response.cursor < eventCursor) eventCursor = 0;
        eventCursor = response.cursor;
      }
      if (response && Array.isArray(response.events)) {
        for (const event of response.events) handleBridgeEvent(event);
      }
      if (response && response.state) applyState(response.state);
      pollFailures = 0;
      pollFailureNotified = false;
    } catch (error) {
      pollFailures += 1;
      console.error("Komi event poll failed", error);
      if (pollFailures >= 3 && !pollFailureNotified) {
        pollFailureNotified = true;
        showToast("error", "Komi lost contact with its background process.");
      }
    } finally {
      pollInFlight = false;
      schedulePoll();
    }
  }

  function showToast(tone, message, duration) {
    if (!message) return;
    const region = $("toast-region");
    const safeTone = Object.prototype.hasOwnProperty.call(NOTICE_ICONS, tone) ? tone : "info";
    const toast = el("div", `toast toast-${safeTone}`);
    toast.append(createIcon(NOTICE_ICONS[safeTone] || "info"), el("span", "toast-text", message));
    const timeout = typeof duration === "number" ? duration : safeTone === "error" ? 9000 : safeTone === "warning" ? 7000 : safeTone === "success" ? 3500 : 4500;
    const dismiss = () => {
      if (toast.classList.contains("is-leaving")) return;
      toast.classList.add("is-leaving");
      setTimeout(() => toast.remove(), 180);
    };
    setTimeout(dismiss, timeout);
    region.appendChild(toast);
    while (region.children.length > 4) region.firstElementChild.remove();
  }

  function sendSetting(key, value) {
    return enqueueApi("update_settings", { [key]: value });
  }

  function bindTextSetting(elementId, key, delay = 220) {
    const input = $(elementId);
    const send = () => sendSetting(key, input.value);
    const later = debounce(send, delay);
    input.addEventListener("input", () => {
      touchedFields.add(elementId);
      later();
    });
    input.addEventListener("change", () => {
      touchedFields.add(elementId);
      later.cancel();
      send();
    });
  }

  function validateStartVolumeInput(send) {
    const input = $("start-volume");
    const value = parsePositiveInteger(input.value);
    if (value === null) {
      localStartVolumeError = "Starting volume must be a positive whole number.";
      setFieldError("start-volume", localStartVolumeError);
      renderValidation();
      return;
    }
    if (localStartVolumeError) {
      localStartVolumeError = null;
      setFieldError("start-volume", null);
    }
    if (send) sendSetting("start_volume", value);
    else renderValidation();
  }

  function requestConversion() {
    if (!state || !state.validation.can_convert || localStartVolumeError) return;
    const existing = state.validation.existing_outputs || [];
    if (existing.length > 0) {
      openConflictDialog(existing);
      return;
    }
    enqueueApi("start_conversion", null);
  }

  function openConflictDialog(existing) {
    const dialog = $("conflict-dialog");
    const list = $("conflict-list");
    list.replaceChildren();
    for (const item of existing.slice(0, 8)) list.appendChild(el("li", "", item.filename));
    if (existing.length > 8) list.appendChild(el("li", "conflict-more", `+ ${existing.length - 8} more`));
    $("conflict-message").textContent = `${existing.length} ${pluralize(
      existing.length,
      "output file"
    )} already ${existing.length === 1 ? "exists" : "exist"} in the output folder. Choose how Komi should continue.`;
    if (!dialog.open) dialog.showModal();
  }

  function chooseConflict(mode) {
    const dialog = $("conflict-dialog");
    if (dialog.open) dialog.close();
    if (mode) enqueueApi("start_conversion", mode);
  }

  function openSettingsDialog() {
    if (!state) return;
    if (!$("settings-dialog").open) $("settings-dialog").showModal();
  }

  function closeSettingsDialog() {
    if ($("settings-dialog").open) $("settings-dialog").close();
  }

  function showExitDialog() {
    if (exitInProgress || !state || (!state.converting && !state.importing)) return;
    const dialog = $("exit-dialog");
    $("exit-message").textContent = state.converting
      ? "A conversion is still running. Completed books will be kept. Komi will cancel the current volume and remove incomplete temporary files before exiting."
      : "Volumes are still being scanned. Komi will stop at the next safe point and exit without adding that folder.";
    $("exit-cancel").disabled = false;
    $("exit-confirm").disabled = false;
    $("exit-confirm").textContent = "Stop and exit";
    if (!dialog.open) dialog.showModal();
  }

  function closeExitDialog() {
    if (exitInProgress) return;
    if ($("exit-dialog").open) $("exit-dialog").close();
  }

  async function confirmExit() {
    if (exitInProgress) return;
    exitInProgress = true;
    $("exit-cancel").disabled = true;
    $("exit-confirm").disabled = true;
    $("exit-confirm").textContent = "Stopping safely…";
    $("exit-message").textContent = "Stopping safely and removing incomplete temporary files…";
    try {
      await callApi("confirm_exit");
    } catch (error) {
      handleBridgeError(error, "confirm_exit");
      exitInProgress = false;
      $("exit-cancel").disabled = false;
      $("exit-confirm").disabled = false;
      $("exit-confirm").textContent = "Stop and exit";
    }
  }

  function requestCancel() {
    if (!state || !state.converting) return;
    setCancelButton(true);
    enqueueApi("cancel_conversion");
  }

  function hasDraggedFiles(event) {
    const types = event.dataTransfer && event.dataTransfer.types;
    if (!types) return false;
    return Array.from(types).includes("Files");
  }

  function setDropActive(active) {
    $("app").classList.toggle("drop-active", Boolean(active));
  }

  function clearExternalDrag() {
    externalDragDepth = 0;
    setDropActive(false);
  }

  function bindExternalDrag() {
    document.addEventListener("dragenter", (event) => {
      if (draggedId || !hasDraggedFiles(event)) return;
      event.preventDefault();
      if (isBusy() || !state) return;
      externalDragDepth += 1;
      setDropActive(true);
    });
    document.addEventListener("dragover", (event) => {
      if (draggedId || !hasDraggedFiles(event)) return;
      event.preventDefault();
      if (isBusy() || !state) return;
      event.dataTransfer.dropEffect = "copy";
      setDropActive(true);
    });
    document.addEventListener("dragleave", (event) => {
      if (draggedId) return;
      if (event.relatedTarget === null) {
        clearExternalDrag();
        return;
      }
      externalDragDepth = Math.max(0, externalDragDepth - 1);
      if (externalDragDepth === 0) setDropActive(false);
    });
    document.addEventListener("drop", (event) => {
      if (draggedId || !hasDraggedFiles(event)) return;
      event.preventDefault();
      clearExternalDrag();
      // pywebview's Python DOM drop handler imports the actual native paths.
    });
    window.addEventListener("blur", clearExternalDrag);
  }

  function clearRowDropMarkers() {
    for (const row of Array.from($("volume-list").children)) {
      row.classList.remove("drag-above", "drag-below");
    }
    $("volume-list").classList.remove("drag-at-end");
  }

  function stopInternalDrag() {
    draggedId = null;
    dropTarget = null;
    clearRowDropMarkers();
  }

  function bindQueueDrag() {
    const list = $("volume-list");
    list.addEventListener("dragstart", (event) => {
      const handle = event.target instanceof Element ? event.target.closest(".drag-handle") : null;
      if (!handle || handle.disabled || !state || isBusy()) {
        event.preventDefault();
        return;
      }
      const row = handle.closest(".volume-row");
      if (!row) return;
      draggedId = row.dataset.id;
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", draggedId);
      try {
        event.dataTransfer.setDragImage(row, 24, 24);
      } catch (error) {
        // setDragImage is an enhancement only.
      }
      setTimeout(() => row.classList.add("dragging"), 0);
    });

    list.addEventListener("dragover", (event) => {
      if (!draggedId || !state || isBusy()) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = "move";
      clearRowDropMarkers();
      const targetRow = event.target instanceof Element ? event.target.closest(".volume-row") : null;
      if (targetRow && targetRow.dataset.id !== draggedId) {
        const rect = targetRow.getBoundingClientRect();
        const before = event.clientY < rect.top + rect.height / 2;
        targetRow.classList.add(before ? "drag-above" : "drag-below");
        dropTarget = { id: targetRow.dataset.id, before };
      } else if (!targetRow) {
        dropTarget = null;
        list.classList.add("drag-at-end");
      } else {
        dropTarget = null;
      }
    });

    list.addEventListener("drop", (event) => {
      if (!draggedId || !state || isBusy()) return;
      event.preventDefault();
      event.stopPropagation();
      const dragged = draggedId;
      const target = dropTarget;
      const dropAtEnd = list.classList.contains("drag-at-end");
      stopInternalDrag();
      const row = findRow(dragged);
      if (row) row.classList.remove("dragging");
      const order = state.queue.map((entry) => entry.id).filter((id) => id !== dragged);
      if (target && target.id !== dragged) {
        let index = order.indexOf(target.id);
        if (index !== -1) {
          if (!target.before) index += 1;
          order.splice(index, 0, dragged);
        }
      } else if (dropAtEnd) {
        order.push(dragged);
      } else {
        return;
      }
      const current = state.queue.map((entry) => entry.id);
      if (order.join("\u0000") !== current.join("\u0000")) enqueueApi("reorder_queue", order);
    });

    list.addEventListener("dragend", () => {
      const row = draggedId ? findRow(draggedId) : null;
      if (row) row.classList.remove("dragging");
      stopInternalDrag();
    });

    list.addEventListener("dragleave", (event) => {
      if (!draggedId) return;
      if (event.relatedTarget instanceof Node && list.contains(event.relatedTarget)) return;
      dropTarget = null;
      clearRowDropMarkers();
    });
  }

  function moveVolumeByKeyboard(id, delta) {
    if (!state || isBusy()) return;
    const order = state.queue.map((entry) => entry.id);
    const index = order.indexOf(id);
    const next = index + delta;
    if (index < 0 || next < 0 || next >= order.length) return;
    [order[index], order[next]] = [order[next], order[index]];
    enqueueApi("reorder_queue", order).then(() => {
      const row = findRow(id);
      const handle = row ? row.querySelector(".drag-handle") : null;
      if (handle && !handle.disabled) handle.focus({ preventScroll: true });
    });
  }

  function onQueueClick(event) {
    if (!(event.target instanceof Element)) return;
    const row = event.target.closest(".volume-row");
    if (!row) return;
    if (event.target.closest(".row-remove")) {
      enqueueApi("remove_volume", row.dataset.id);
      return;
    }
    if (event.target.closest(".book-message")) {
      const entry = findQueueEntry(row.dataset.id);
      if (entry && entry.message) showToast("error", entry.message, 10000);
    }
  }

  function onQueueChange(event) {
    if (!(event.target instanceof Element)) return;
    const row = event.target.closest(".volume-row");
    if (!row) return;
    if (event.target.matches(".volume-number")) {
      enqueueApi("set_volume_number", row.dataset.id, event.target.value);
    }
  }

  function onQueueKeydown(event) {
    if (!(event.target instanceof Element)) return;
    if (event.target.matches(".volume-number") && event.key === "Enter") {
      event.preventDefault();
      event.target.blur();
      return;
    }
    if (
      event.target.closest(".drag-handle") &&
      event.altKey &&
      (event.key === "ArrowUp" || event.key === "ArrowDown")
    ) {
      event.preventDefault();
      const row = event.target.closest(".volume-row");
      if (row) moveVolumeByKeyboard(row.dataset.id, event.key === "ArrowUp" ? -1 : 1);
    }
  }

  function bindDialogs() {
    $("open-app-settings").addEventListener("click", openSettingsDialog);
    $("close-app-settings").addEventListener("click", closeSettingsDialog);
    $("settings-done").addEventListener("click", closeSettingsDialog);
    $("settings-dialog").addEventListener("click", (event) => {
      if (event.target === event.currentTarget) closeSettingsDialog();
    });
    $("conflict-cancel").addEventListener("click", () => chooseConflict(null));
    $("conflict-skip").addEventListener("click", () => chooseConflict("skip_existing"));
    $("conflict-replace").addEventListener("click", () => chooseConflict("replace_existing"));
    $("conflict-dialog").addEventListener("click", (event) => {
      if (event.target === event.currentTarget) chooseConflict(null);
    });
    $("exit-cancel").addEventListener("click", closeExitDialog);
    $("exit-confirm").addEventListener("click", confirmExit);
    $("exit-dialog").addEventListener("cancel", (event) => {
      if (exitInProgress) event.preventDefault();
    });
  }

  function bindUi() {
    for (const button of document.querySelectorAll('[data-action="add-volumes"]')) {
      button.addEventListener("click", () => enqueueApi("choose_volumes"));
    }
    for (const button of document.querySelectorAll('[data-action="import-series"]')) {
      button.addEventListener("click", () => enqueueApi("choose_series"));
    }

    bindTextSetting("series", "series");
    bindTextSetting("author", "author");
    bindTextSetting("title-template", "title_template");
    bindTextSetting("output-directory", "output_directory");
    bindTextSetting("language-custom", "language");

    $("start-volume").addEventListener("input", () => validateStartVolumeInput(true));
    $("start-volume").addEventListener("change", () => validateStartVolumeInput(false));

    $("language-select").addEventListener("change", () => {
      const value = $("language-select").value;
      if (value === "custom") {
        touchedFields.add("language-custom");
        customLanguageMode = true;
        $("language-custom").hidden = false;
        $("language-custom").focus();
        sendSetting("language", $("language-custom").value);
      } else {
        touchedFields.delete("language-custom");
        customLanguageMode = false;
        $("language-custom").hidden = true;
        sendSetting("language", value);
      }
    });

    for (const radio of document.querySelectorAll('input[name="direction"]')) {
      radio.addEventListener("change", () => {
        if (radio.checked) sendSetting("direction", radio.value);
      });
    }
    for (const radio of document.querySelectorAll('input[name="output-format"]')) {
      radio.addEventListener("change", () => {
        if (radio.checked) sendSetting("output_format", radio.value);
      });
    }
    for (const radio of document.querySelectorAll('input[name="theme"]')) {
      radio.addEventListener("change", () => {
        if (radio.checked) sendSetting("theme", radio.value);
      });
    }
    $("verify-toggle").addEventListener("change", () =>
      sendSetting("verify", $("verify-toggle").checked)
    );
    $("open-output-toggle").addEventListener("change", () =>
      sendSetting("open_output_after", $("open-output-toggle").checked)
    );

    $("browse-output").addEventListener("click", () => enqueueApi("choose_output_directory"));
    $("clear-all").addEventListener("click", () => enqueueApi("clear_queue"));
    $("reset-numbering").addEventListener("click", () => enqueueApi("reset_volume_numbers"));
    $("convert-button").addEventListener("click", requestConversion);
    $("cancel-button").addEventListener("click", requestCancel);
    $("result-open-folder").addEventListener("click", () => enqueueApi("open_output_folder"));

    $("volume-list").addEventListener("click", onQueueClick);
    $("volume-list").addEventListener("change", onQueueChange);
    $("volume-list").addEventListener("keydown", onQueueKeydown);
    bindQueueDrag();
    bindExternalDrag();
    bindDialogs();

    const themeQuery = window.matchMedia("(prefers-color-scheme: dark)");
    if (typeof themeQuery.addEventListener === "function") {
      themeQuery.addEventListener("change", () => {
        if (state && state.settings.theme === "system") applyTheme();
      });
    }
  }

  async function initialize() {
    try {
      const initial = await callApi("get_state");
      if (!isStateObject(initial)) throw new Error("Invalid initial state");
      applyState(initial);
      eventCursor = 0;
      schedulePoll(20);
    } catch (error) {
      console.error("Komi initial state could not be loaded", error);
      showToast("error", "Komi could not load its initial state. Retrying…");
      booted = false;
      setTimeout(bootIfReady, 500);
    }
  }

  function bootIfReady() {
    if (booted) return;
    if (!bridgeReady() || typeof window.pywebview.api.get_state !== "function") {
      setTimeout(bootIfReady, 120);
      return;
    }
    booted = true;
    initialize();
  }

  // app.js is deferred, so the static DOM is available here.
  bindUi();
  window.addEventListener("pywebviewready", bootIfReady);
  bootIfReady();
})();
