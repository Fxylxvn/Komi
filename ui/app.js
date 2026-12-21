/* Komi v0.2.1 — offline vanilla JavaScript interface and pywebview bridge client. */

"use strict";

(() => {
  const POPULAR_LANGUAGES = ["pl", "en", "ja", "de", "fr", "es", "it"];
  const STATUS_LABEL_KEYS = {
    pending: "status.pending",
    converting: "status.converting",
    verifying: "status.verifying",
    completed: "status.completed",
    failed: "status.failed",
    skipped: "status.skipped",
    cancelled: "status.cancelled",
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
  const STAGE_LABEL_KEYS = {
    starting: "progress.stage.starting",
    converting: "progress.stage.converting",
    verifying: "progress.stage.verifying",
    completed: "progress.stage.completed",
    skipped: "progress.stage.skipped",
    failed: "progress.stage.failed",
    cancelled: "progress.stage.cancelled",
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
    "chevron-left",
    "chevron-right",
    "copy",
    "sliders-horizontal",
    "zoom-in",
    "zoom-out",
    "eye",
    "eye-off",
    "star",
  ]);
  const EARLY_ENGLISH = {
    "error.actionFailed": "Komi could not complete that action. Check the log for details.",
    "error.initialState": "Komi could not load its initial state. Retrying…",
    "bridge.notReady": "The Komi bridge is not ready.",
  };
  const PROCESSING_SLIDER_FIELDS = [
    "auto_crop_tolerance",
    "auto_crop_safety",
    "brightness",
    "contrast",
    "gamma",
    "sharpness",
    "output_margin",
    "jpeg_quality",
  ];
  const PROCESSING_CROP_FIELDS = ["crop_top", "crop_bottom", "crop_left", "crop_right"];
  const PROCESSING_TOGGLE_FIELDS = ["auto_crop", "grayscale"];
  const PROCESSING_ALL_FIELDS = [
    ...PROCESSING_TOGGLE_FIELDS,
    ...PROCESSING_SLIDER_FIELDS,
    ...PROCESSING_CROP_FIELDS,
  ];
  const PROCESSING_RANGES = {
    auto_crop_tolerance: [0, 100],
    auto_crop_safety: [0, 100],
    crop_top: [0, 95],
    crop_bottom: [0, 95],
    crop_left: [0, 95],
    crop_right: [0, 95],
    brightness: [0.5, 1.5],
    contrast: [0.5, 1.5],
    gamma: [0.2, 3],
    sharpness: [0, 2],
    output_margin: [0, 20],
    jpeg_quality: [50, 100],
  };
  const COMPRESSION_MODES = ["lossless", "smart", "custom"];
  const COMPRESSION_FORMATS = ["png", "jpeg"];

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
  let importChoiceSubmitting = false;
  let editor = null;
  let editorOpening = false;
  let editorPreviewTimer = null;
  let editorPreviewToken = 0;
  let editorThumbnailCache = new Map();
  let editorThumbnailQueue = [];
  let editorThumbnailPending = new Set();
  let editorThumbnailActive = 0;
  let editorThumbnailGeneration = 0;
  let editorThumbnailObserver = null;
  let editorResizeObserver = null;
  let editorDragPage = null;
  let editorDropTarget = null;
  let editorReturnFocus = null;
  let copySourceId = null;
  let lastAppliedLanguage = null;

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

  function uiLanguage() {
    return state && state.settings && state.settings.ui_language === "pl" ? "pl" : "en";
  }

  function t(key, params) {
    const values = params || {};
    const catalog = state && state.translations ? state.translations : EARLY_ENGLISH;
    const template = Object.prototype.hasOwnProperty.call(catalog, key)
      ? catalog[key]
      : Object.prototype.hasOwnProperty.call(EARLY_ENGLISH, key)
        ? EARLY_ENGLISH[key]
        : key;
    return String(template).replace(/\{\{(\w+)\}\}/g, (match, name) =>
      Object.prototype.hasOwnProperty.call(values, name) ? String(values[name]) : match
    );
  }

  function pluralCategory(count) {
    const whole = Math.abs(Number(count) || 0);
    if (uiLanguage() === "pl") {
      if (whole === 1) return "one";
      if (whole % 10 >= 2 && whole % 10 <= 4 && (whole % 100 < 12 || whole % 100 > 14)) return "few";
      return Number.isInteger(Number(count)) ? "many" : "other";
    }
    return whole === 1 ? "one" : "other";
  }

  function tp(key, count, params) {
    const category = pluralCategory(count);
    const catalog = state && state.translations ? state.translations : EARLY_ENGLISH;
    let templateKey = key;
    for (const candidate of [`${key}.${category}`, `${key}.other`]) {
      if (Object.prototype.hasOwnProperty.call(catalog, candidate)) {
        templateKey = candidate;
        break;
      }
    }
    return t(templateKey, Object.assign({ count }, params || {}));
  }

  function countLabel(unit, count) {
    return tp(`unit.${unit}`, count, { count: formatCount(count) });
  }

  function applyTranslations() {
    if (!state || !state.translations) return;
    document.documentElement.lang = uiLanguage();
    for (const node of document.querySelectorAll("[data-i18n]")) {
      node.textContent = t(node.dataset.i18n);
    }
    for (const node of document.querySelectorAll("[data-i18n-aria]")) {
      node.setAttribute("aria-label", t(node.dataset.i18nAria));
    }
    for (const node of document.querySelectorAll("[data-i18n-title]")) {
      node.setAttribute("title", t(node.dataset.i18nTitle));
    }
    for (const node of document.querySelectorAll("[data-i18n-placeholder]")) {
      node.setAttribute("placeholder", t(node.dataset.i18nPlaceholder));
    }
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
    return Number(value).toLocaleString(uiLanguage() === "pl" ? "pl-PL" : "en-US");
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
    return Boolean(
      state && (state.importing || state.converting || state.pending_import_choice)
    );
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

  function fieldTranslation(field) {
    return t(`processing.field.${field}`);
  }

  function bridgeReady() {
    return Boolean(window.pywebview && window.pywebview.api);
  }

  function callApi(name, ...args) {
    if (!bridgeReady() || typeof window.pywebview.api[name] !== "function") {
      return Promise.reject(new Error(t("bridge.notReady")));
    }
    return window.pywebview.api[name](...args);
  }

  function handleBridgeError(error, actionName) {
    console.error(`Komi bridge error while calling ${actionName}`, error);
    showToast("error", t("error.actionFailed"));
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
    if (event.kind === "import_choice_required") {
      if (!importChoiceSubmitting) {
        showImportChoiceDialog(Array.isArray(event.paths) ? event.paths : []);
      }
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
    const previousLanguage = previous && previous.settings ? previous.settings.ui_language : null;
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
    applyTranslations();
    if (localStartVolumeError) localStartVolumeError = t("validation.startVolumeLocal");
    syncFormControls();
    renderQueue();
    renderValidation();
    updateBusyStates();
    renderImportBanner();
    renderConversionArea();
    renderResultBanner();
    renderSummary();
    if (state.pending_import_choice) {
      if (!$("import-choice-dialog").open && !importChoiceSubmitting) {
        showImportChoiceDialog(state.pending_import_choice.paths || []);
      }
    } else if ($("import-choice-dialog").open) {
      $("import-choice-dialog").close();
    }
    if (editor) refreshEditorAfterState(previousLanguage);
    lastAppliedLanguage = state.settings.ui_language;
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
    $("ui-language-select").value = settings.ui_language;
    $("verify-toggle").checked = Boolean(settings.verify);
    $("open-output-toggle").checked = Boolean(settings.open_output_after);
    $("format-note").textContent =
      settings.output_format === "kepub"
        ? t("format.kepubNote")
        : t("format.cbzNote");
    const customProcessing = state.queue.some((entry) => entry.has_custom_processing);
    const lossyProcessing = state.queue.some((entry) => entry.processing_lossy);
    $("quality-note-text").textContent = t(
      customProcessing
        ? lossyProcessing
          ? "quality.mixedLossy"
          : "quality.mixedLossless"
        : "quality.original"
    );
    $("quality-note").title = t("quality.noteTitle");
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
      preview.textContent = validation.title_preview_error || t("preview.unavailable");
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
    for (const candidate of [".volume-number", ".drag-handle", ".row-remove", ".book-message", ".row-edit", ".row-copy"]) {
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
    $("volume-count").textContent = countLabel("volume", state.queue.length);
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
    const label = t(STATUS_LABEL_KEYS[safeStatus] || "status.pending");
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
    const displayName = entry.title || entry.folder_name;

    const handle = el("button", "drag-handle");
    handle.type = "button";
    handle.disabled = busy;
    handle.draggable = !busy;
    handle.title = t("row.dragTitle");
    handle.setAttribute("aria-label", t("row.dragAria", { name: displayName }));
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
    numberInput.setAttribute("aria-label", t("row.numberAria", { name: displayName }));
    numberInput.title = entry.is_manual
      ? t("row.numberManualTitle", { auto: entry.auto_number })
      : t("row.numberAutoTitle", { number: entry.number });
    numberField.append(hash, numberInput);

    const thumb = el("div", "thumb");
    thumb.title = t("row.thumbTitle", { name: entry.folder_name });
    if (entry.thumbnail) {
      const image = el("img");
      image.src = entry.thumbnail;
      image.alt = "";
      image.draggable = false;
      thumb.appendChild(image);
    } else {
      thumb.appendChild(createIcon("image"));
      thumb.setAttribute("role", "img");
      thumb.setAttribute("aria-label", t("row.noPreview"));
    }

    const info = el("div", "book-info");
    let placeholder = t("row.titleUnavailable");
    if (state.validation.title_template_error) {
      placeholder = t("row.fixTemplate");
    } else if (!entry.title) {
      placeholder = t("row.titlePlaceholder");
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
      countLabel("page", entry.pages)
    );
    const size = el("span", "book-meta", formatBytes(entry.input_bytes));
    const dotOne = el("span", "meta-dot", "·");
    const dotTwo = el("span", "meta-dot", "·");
    dotOne.setAttribute("aria-hidden", "true");
    dotTwo.setAttribute("aria-hidden", "true");
    subline.append(source, dotOne, pages, dotTwo, size);
    info.append(title, subline);
    const flags = el("div", "book-flags");
    if (entry.has_custom_processing) {
      const flag = el("span", "book-flag is-processing");
      flag.append(createIcon("sliders-horizontal"), el("span", "", t("queue.customProcessing")));
      flags.appendChild(flag);
    }
    if (entry.processing_lossy) {
      const flag = el("span", "book-flag is-lossy");
      flag.append(createIcon("info"), el("span", "", t("queue.lossyCompression")));
      flag.title = t("queue.lossyCompressionHint");
      flags.appendChild(flag);
    }
    if (entry.has_page_edits) {
      const flag = el("span", "book-flag is-pages");
      flag.append(createIcon("image"), el("span", "", t("queue.pagesEdited")));
      flag.title = t("editor.includedCount", {
        included: entry.included_pages,
        total: entry.pages,
      });
      flags.appendChild(flag);
    }
    if (flags.children.length > 0) info.appendChild(flags);
    if (entry.status === "failed" && entry.message) {
      const message = el("button", "book-message", entry.message);
      message.type = "button";
      message.title = t("row.showErrorTitle");
      message.setAttribute("aria-label", t("row.showErrorAria", { name: entry.folder_name }));
      info.appendChild(message);
    }

    const status = createStatusElement(entry.status, entry.message);

    const actions = el("div", "row-actions");
    const edit = el("button", "row-action row-edit");
    edit.type = "button";
    edit.disabled = busy;
    edit.title = t("queue.editHint");
    edit.setAttribute("aria-label", t("queue.openEditorAria", { name: displayName }));
    edit.appendChild(createIcon("sliders-horizontal"));

    const copy = el("button", "row-action row-copy");
    copy.type = "button";
    copy.disabled = busy || state.queue.length < 2;
    copy.title = t("queue.copySettings");
    copy.setAttribute("aria-label", t("queue.copySettings"));
    copy.appendChild(createIcon("copy"));

    const remove = el("button", "row-remove");
    remove.type = "button";
    remove.disabled = busy;
    remove.title = t("row.removeTitle");
    remove.setAttribute("aria-label", t("row.removeAria", { name: entry.folder_name }));
    remove.appendChild(createIcon("x"));

    actions.append(edit, copy, remove);
    row.append(handle, numberField, thumb, info, status, actions);
    return row;
  }

  function renderSummary() {
    if (!state) return;
    const summary = state.summary;
    $("queue-summary").textContent =
      summary.volumes === 0
        ? t("summary.empty")
        : t("summary.combined", {
            volumes: countLabel("volume", summary.volumes),
            pages: countLabel("page", summary.pages),
            size: formatBytes(summary.input_bytes),
          });
  }

  function renderImportBanner() {
    const banner = $("import-banner");
    if (!state || !state.importing) {
      banner.hidden = true;
      return;
    }
    banner.hidden = false;
    let text = t("import.inspecting");
    if (latestImport) {
      if (latestImport.total === 0) {
        text = t("import.checking");
      } else if (latestImport.processed < latestImport.total) {
        const next = latestImport.processed + 1;
        const name = latestImport.current
          ? t("import.current", { name: latestImport.current })
          : "";
        text = t("import.scanning", {
          next,
          total: latestImport.total,
          name,
          added: countLabel("volume", latestImport.added),
        });
      } else {
        text = t("import.finishing", {
          added: countLabel("volume", latestImport.added),
        });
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
      ? first.title || t("progress.preparing")
      : t("progress.preparing");
    $("progress-volume").textContent = t("progress.volumePosition", {
      index: 1,
      total: state.queue.length,
    });
    $("progress-operation").textContent = t("progress.stage.starting");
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
    button.textContent = cancelling ? t("progress.cancelling") : t("progress.cancel");
  }

  function renderProgress(event) {
    if (!state || !state.converting) return;
    $("progress-title").textContent = event.title || t("progress.preparing");
    $("progress-volume").textContent = t("progress.volumePosition", {
      index: event.volume_index,
      total: event.volume_total,
    });
    $("progress-operation").textContent =
      t(STAGE_LABEL_KEYS[event.stage] || "progress.stage.converting");
    let pages = "";
    if (event.total_pages > 0) {
      if (event.stage === "completed") {
        pages = countLabel("page", event.total_pages);
      } else if (event.stage === "failed" || event.stage === "skipped") {
        pages = event.stage === "failed" ? t("progress.volumeFailed") : t("progress.alreadyPresent");
      } else {
        pages = t(event.stage === "verifying" ? "progress.verifyingPage" : "progress.page", {
          current: formatCount(event.current_page),
          total: formatCount(event.total_pages),
        });
      }
    } else if (event.stage === "starting") {
      pages = t("progress.checkingFolder");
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
    if (report.outcome === "cancelled") parts.push(t("result.cancelledTitle"));
    if (report.outcome === "error") parts.push(t("result.stoppedTitle"));
    parts.push(t("result.converted", { count: formatCount(report.converted) }));
    parts.push(t("result.failed", { count: formatCount(report.failed) }));
    parts.push(t("result.skipped", { count: formatCount(report.skipped) }));
    if (report.cancelled) {
      parts.push(t("result.cancelled", { count: formatCount(report.cancelled) }));
    }
    $("result-text").textContent = parts.join(" · ");
    $("result-detail").textContent = t("result.detail", {
      duration: formatDuration(report.total_seconds),
      size: formatBytes(report.total_output_bytes),
    });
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
        showToast("error", t("error.connectionLost"));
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
      localStartVolumeError = t("validation.startVolumeLocal");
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
    if (existing.length > 8) {
      list.appendChild(
        el("li", "conflict-more", t("conflict.more", { count: existing.length - 8 }))
      );
    }
    $("conflict-message").textContent = tp("conflict.message", existing.length, {
      count: formatCount(existing.length),
    });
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
      ? t("dialog.exitConverting")
      : t("dialog.exitImporting");
    $("exit-cancel").disabled = false;
    $("exit-confirm").disabled = false;
    $("exit-confirm").textContent = t("dialog.exitStop");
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
    $("exit-confirm").textContent = t("dialog.exitStopping");
    $("exit-message").textContent = t("dialog.exitStoppingDetail");
    try {
      await callApi("confirm_exit");
    } catch (error) {
      handleBridgeError(error, "confirm_exit");
      exitInProgress = false;
      $("exit-cancel").disabled = false;
      $("exit-confirm").disabled = false;
      $("exit-confirm").textContent = t("dialog.exitStop");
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
    if (event.target.closest(".row-edit")) {
      openVolumeEditor(row.dataset.id, event.target.closest(".row-edit"));
      return;
    }
    if (event.target.closest(".row-copy")) {
      openCopyDialog(row.dataset.id);
      return;
    }
    if (event.target.closest(".book-message")) {
      const entry = findQueueEntry(row.dataset.id);
      if (entry && entry.message) showToast("error", entry.message, 10000);
      return;
    }
    if (
      event.target.closest(
        "button, input, select, textarea, a, label, .drag-handle, .volume-number"
      )
    ) {
      return;
    }
    if (!isBusy()) openVolumeEditor(row.dataset.id, row.querySelector(".row-edit"));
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

  // Copy processing settings dialog

  function renderCopyDialog() {
    const source = findQueueEntry(copySourceId);
    if (!source) return;
    $("copy-source-title").textContent = source.title || source.folder_name;
    $("copy-source-mode").textContent = source.has_custom_processing
      ? t("editor.processingEnabled")
      : t("copy.sourceDefault");
    const targets = state.queue.filter((entry) => entry.id !== copySourceId);
    const list = $("copy-target-list");
    list.replaceChildren();
    for (const target of targets) {
      const label = el("label", "copy-target");
      const checkbox = el("input");
      checkbox.type = "checkbox";
      checkbox.value = target.id;
      checkbox.addEventListener("change", updateCopySelection);
      const title = el("span", "copy-target-title", target.title || target.folder_name);
      title.title = target.title || target.folder_name;
      label.append(checkbox, title);
      if (target.has_custom_processing) {
        label.appendChild(el("span", "copy-target-flag", t("queue.customProcessing")));
      }
      list.appendChild(label);
    }
    $("copy-no-targets").hidden = targets.length > 0;
    $("copy-select-all").disabled = targets.length === 0;
    $("copy-all").disabled = targets.length === 0;
    updateCopySelection();
  }

  function copyTargetIds() {
    return Array.from($("copy-target-list").querySelectorAll('input[type="checkbox"]:checked')).map(
      (input) => input.value
    );
  }

  function updateCopySelection() {
    const count = copyTargetIds().length;
    $("copy-selected").textContent = t("copy.copySelected", { count });
    $("copy-selected").disabled = count === 0 || isBusy();
  }

  function openCopyDialog(sourceId) {
    if (!state || isBusy()) return;
    const source = findQueueEntry(sourceId);
    if (!source) return;
    if (state.queue.length < 2) {
      showToast("info", t("copy.notice.no_targets"));
      return;
    }
    copySourceId = sourceId;
    renderCopyDialog();
    const dialog = $("copy-settings-dialog");
    if (!dialog.open) dialog.showModal();
  }

  function closeCopyDialog() {
    const dialog = $("copy-settings-dialog");
    if (dialog.open) dialog.close();
    copySourceId = null;
  }

  function submitCopySettings(targetIds) {
    const sourceId = copySourceId;
    if (!sourceId) return;
    if (Array.isArray(targetIds) && targetIds.length === 0) return;
    closeCopyDialog();
    enqueueApi("copy_processing_settings", sourceId, targetIds);
  }

  function bindCopyDialog() {
    $("copy-close").addEventListener("click", closeCopyDialog);
    $("copy-cancel").addEventListener("click", closeCopyDialog);
    $("copy-all").addEventListener("click", () => submitCopySettings(null));
    $("copy-selected").addEventListener("click", () => submitCopySettings(copyTargetIds()));
    $("copy-select-all").addEventListener("click", () => {
      for (const checkbox of $("copy-target-list").querySelectorAll('input[type="checkbox"]')) {
        checkbox.checked = true;
      }
      updateCopySelection();
    });
    $("copy-settings-dialog").addEventListener("click", (event) => {
      if (event.target === event.currentTarget) closeCopyDialog();
    });
    $("copy-settings-dialog").addEventListener("cancel", () => {
      copySourceId = null;
    });
  }

  // Ambiguous drag-and-drop import choice

  function showImportChoiceDialog(paths) {
    const list = $("import-choice-paths");
    list.replaceChildren();
    for (const name of paths || []) list.appendChild(el("li", "", name));
    const dialog = $("import-choice-dialog");
    if (!dialog.open) dialog.showModal();
  }

  async function resolveImportChoice(choice) {
    const dialog = $("import-choice-dialog");
    if (dialog.open) dialog.close();
    importChoiceSubmitting = true;
    await enqueueApi("resolve_import_choice", choice);
    importChoiceSubmitting = false;
    if (state && state.pending_import_choice && !dialog.open) {
      showImportChoiceDialog(state.pending_import_choice.paths || []);
    }
  }

  function bindImportChoiceDialog() {
    $("import-choice-chapters").addEventListener("click", () =>
      resolveImportChoice("chapters")
    );
    $("import-choice-separate").addEventListener("click", () =>
      resolveImportChoice("separate")
    );
    $("import-choice-cancel").addEventListener("click", () =>
      resolveImportChoice("cancel")
    );
    $("import-choice-dialog").addEventListener("cancel", (event) => {
      event.preventDefault();
      resolveImportChoice("cancel");
    });
  }

  // Volume editor

  async function openVolumeEditor(id, trigger) {
    if (!state || isBusy() || editor || editorOpening) return;
    editorOpening = true;
    editorReturnFocus = trigger instanceof HTMLElement ? trigger : null;
    try {
      const result = await callApi("get_volume_editor", id);
      if (!result || !result.ok) {
        showToast("error", (result && result.error) || t("error.actionFailed"));
        return;
      }
      startEditorSession(result.editor);
    } catch (error) {
      handleBridgeError(error, "get_volume_editor");
    } finally {
      editorOpening = false;
    }
  }

  function startEditorSession(data) {
    const order = Array.isArray(data.page_order) ? data.page_order.slice() : [];
    const requested = data.effective_cover;
    const selected =
      Number.isInteger(requested) && order.includes(requested) ? requested : order[0];
    editor = {
      volumeId: data.volume_id,
      title: data.title || data.folder_name,
      folderName: data.folder_name,
      pages: data.pages,
      order,
      excluded: new Set(data.excluded || []),
      cover: Number.isInteger(data.cover) ? data.cover : null,
      selectedIndex: selected,
      settings: Object.assign({}, data.processing),
      defaults: Object.assign({}, data.defaults),
      isKepub: Boolean(data.is_kepub),
      outputFormat: data.output_format,
      preview: null,
      previewPending: false,
      previewError: null,
      zoomMode: "fit",
      zoomScale: 1,
      currentScale: 1,
      panX: 0,
      panY: 0,
      holdOriginal: false,
      invalidFields: new Set(),
      applying: false,
      panPointer: null,
      thumbnailErrorNotified: false,
    };
    editorPreviewToken += 1;
    clearTimeout(editorPreviewTimer);
    editorPreviewTimer = null;
    editorThumbnailGeneration += 1;
    editorThumbnailCache = new Map();
    editorThumbnailQueue = [];
    editorThumbnailPending = new Set();
    $("editor-page-list").scrollTop = 0;
    document.querySelector(".editor-controls-scroll").scrollTop = 0;
    $("editor-view").hidden = false;
    $("app").classList.add("editor-open");
    document.body.classList.add("editor-open");
    syncEditorControls();
    renderEditor();
    scheduleEditorPreview({ immediate: true, clear: true });
    $("editor-viewport").focus({ preventScroll: true });
  }

  function closeEditorSession(options) {
    if (!editor) return;
    const session = editor;
    editor = null;
    clearTimeout(editorPreviewTimer);
    editorPreviewTimer = null;
    editorPreviewToken += 1;
    editorThumbnailGeneration += 1;
    if (editorThumbnailObserver) {
      editorThumbnailObserver.disconnect();
      editorThumbnailObserver = null;
    }
    editorThumbnailQueue = [];
    editorThumbnailPending = new Set();
    editorThumbnailCache = new Map();
    $("editor-view").hidden = true;
    $("app").classList.remove("editor-open");
    document.body.classList.remove("editor-open");
    $("editor-image").removeAttribute("src");
    $("editor-image").hidden = true;
    $("editor-loading").hidden = true;
    $("editor-excluded-overlay").hidden = true;
    const restore = !options || options.restoreFocus !== false;
    if (restore) {
      let target =
        editorReturnFocus && editorReturnFocus.isConnected ? editorReturnFocus : null;
      if (!target) {
        const row = findRow(session.volumeId);
        target = row ? row.querySelector(".row-edit") : null;
      }
      if (target && !target.disabled) target.focus({ preventScroll: true });
    }
    editorReturnFocus = null;
  }

  function cancelEditorSession() {
    if (!editor || editor.applying) return;
    closeEditorSession();
  }

  function editorEffectiveCover() {
    if (!editor) return null;
    const included = editor.order.filter((index) => !editor.excluded.has(index));
    if (!included.length) return null;
    if (editor.cover !== null && included.includes(editor.cover)) return editor.cover;
    return included[0];
  }

  function editorIncludedCount() {
    return editor ? editor.order.filter((index) => !editor.excluded.has(index)).length : 0;
  }

  function editorPageInfo(pageIndex) {
    return editor ? editor.pages.find((page) => page.index === pageIndex) || null : null;
  }

  function processingIsEnabled(settings, defaults) {
    return Boolean(
      settings.auto_crop ||
        settings.grayscale ||
        Number(settings.crop_top) > 0 ||
        Number(settings.crop_bottom) > 0 ||
        Number(settings.crop_left) > 0 ||
        Number(settings.crop_right) > 0 ||
        Number(settings.brightness) !== Number(defaults.brightness) ||
        Number(settings.contrast) !== Number(defaults.contrast) ||
        Number(settings.gamma) !== Number(defaults.gamma) ||
        Number(settings.sharpness) !== Number(defaults.sharpness) ||
        Number(settings.output_margin) > Number(defaults.output_margin)
    );
  }

  function processingFieldIsDefault(field) {
    if (!editor) return true;
    if (PROCESSING_TOGGLE_FIELDS.includes(field)) {
      return Boolean(editor.settings[field]) === Boolean(editor.defaults[field]);
    }
    return Number(editor.settings[field]) === Number(editor.defaults[field]);
  }

  function editorProcessingControl(field) {
    return document.querySelector(`[data-processing-field="${field}"]`);
  }

  function shortNumber(value) {
    const number = Number(value);
    return Number.isInteger(number) ? String(number) : String(Number(number.toFixed(2)));
  }

  function formatProcessingValue(field, value) {
    if (field === "gamma") return Number(value).toFixed(2);
    if (field === "jpeg_quality") return String(Math.round(Number(value)));
    if (field === "auto_crop_tolerance" || field === "auto_crop_safety") {
      return t("processing.pxValue", { value: Math.round(Number(value)) });
    }
    if (field === "brightness" || field === "contrast" || field === "sharpness") {
      return t("processing.percentValue", { value: Math.round(Number(value) * 100) });
    }
    return t("processing.percentValue", { value: shortNumber(value) });
  }

  function editorCompressionHintKey(settings) {
    if (settings.compression_mode === "smart") return "compression.smartHint";
    if (settings.compression_mode === "custom") {
      return settings.custom_format === "jpeg"
        ? "compression.customJpegHint"
        : "compression.customPngHint";
    }
    return "compression.losslessHint";
  }

  function editorCompressionIsLossy() {
    if (!editor || !processingIsEnabled(editor.settings, editor.defaults)) return false;
    if (editor.settings.compression_mode === "custom") {
      return editor.settings.custom_format === "jpeg";
    }
    if (editor.settings.compression_mode === "smart") {
      return editor.pages.some(
        (page) => page.format === "JPEG" && !editor.excluded.has(page.index)
      );
    }
    return false;
  }

  function refreshEditorCompressionChrome() {
    if (!editor) return;
    const settings = editor.settings;
    const isCustom = settings.compression_mode === "custom";
    const customJpeg = isCustom && settings.custom_format === "jpeg";
    $("compression-custom-controls").hidden = !isCustom;
    $("compression-jpeg-quality").hidden = !customJpeg;
    $("compression-hint").textContent = t(editorCompressionHintKey(settings), {
      quality: settings.jpeg_quality,
    });
    const reset = $("editor-reset-compression");
    const defaults = editor.defaults;
    const isDefault =
      settings.compression_mode === defaults.compression_mode &&
      settings.custom_format === defaults.custom_format &&
      Number(settings.jpeg_quality) === Number(defaults.jpeg_quality);
    reset.disabled = editor.applying || isDefault;
    const resetLabel = t("compression.reset");
    reset.title = resetLabel;
    reset.setAttribute("aria-label", resetLabel);
  }

  function syncEditorCompressionControls() {
    if (!editor) return;
    setRadioGroup("compression-mode", editor.settings.compression_mode);
    setRadioGroup("compression-format", editor.settings.custom_format);
    refreshEditorCompressionChrome();
  }

  function validateEditorProcessing() {
    if (!editor) return { error: null };
    for (const field of PROCESSING_ALL_FIELDS) {
      if (editor.invalidFields.has(field) || !Number.isFinite(Number(editor.settings[field]))) {
        return {
          error: t("processing.error.not_number", { field: fieldTranslation(field) }),
          invalidField: field,
        };
      }
      if (!PROCESSING_TOGGLE_FIELDS.includes(field)) {
        const [min, max] = PROCESSING_RANGES[field];
        const value = Number(editor.settings[field]);
        if (value < min || value > max) {
          return {
            error: t("processing.error.out_of_range", {
              field: fieldTranslation(field),
              min: shortNumber(min),
              max: shortNumber(max),
            }),
            invalidField: field,
          };
        }
      }
    }
    if (Number(editor.settings.crop_top) + Number(editor.settings.crop_bottom) >= 100) {
      return { error: t("processing.error.crop_vertical"), invalidField: "crop_vertical" };
    }
    if (Number(editor.settings.crop_left) + Number(editor.settings.crop_right) >= 100) {
      return { error: t("processing.error.crop_horizontal"), invalidField: "crop_horizontal" };
    }
    return { error: null };
  }

  function syncEditorControls() {
    if (!editor) return;
    for (const field of PROCESSING_ALL_FIELDS) {
      const control = editorProcessingControl(field);
      if (!control) continue;
      if (PROCESSING_TOGGLE_FIELDS.includes(field)) control.checked = Boolean(editor.settings[field]);
      else if (!editor.invalidFields.has(field)) control.value = String(editor.settings[field]);
    }
    syncEditorCompressionControls();
    refreshEditorProcessingMeta();
  }

  function refreshEditorProcessingMeta() {
    if (!editor) return;
    const enabled = processingIsEnabled(editor.settings, editor.defaults);
    const validation = validateEditorProcessing();
    for (const field of PROCESSING_SLIDER_FIELDS) {
      const label = document.getElementById(`value-${field}`);
      if (label) label.textContent = formatProcessingValue(field, editor.settings[field]);
      const range = editorProcessingControl(field);
      if (range && range.type === "range") {
        range.setAttribute("aria-valuetext", formatProcessingValue(field, editor.settings[field]));
      }
    }
    for (const button of document.querySelectorAll("#editor-view [data-reset-field]")) {
      const field = button.dataset.resetField;
      button.disabled = editor.applying || processingFieldIsDefault(field);
      const label = t("processing.reset", { name: fieldTranslation(field) });
      button.title = label;
      button.setAttribute("aria-label", label);
    }
    const cropError = $("processing-crop-error");
    cropError.textContent = validation.error || "";
    cropError.hidden = !validation.error;
    for (const field of PROCESSING_CROP_FIELDS) {
      const input = editorProcessingControl(field);
      if (!input) continue;
      if (validation.error) input.setAttribute("aria-invalid", "true");
      else input.removeAttribute("aria-invalid");
    }
    let modeTitleKey = "editor.processingDisabled";
    let modeHintKey = "editor.processingDisabledHint";
    if (enabled) {
      if (editor.settings.compression_mode === "smart") {
        modeTitleKey = "editor.processingEnabledSmart";
        modeHintKey = "editor.processingEnabledSmartHint";
      } else if (
        editor.settings.compression_mode === "custom" &&
        editor.settings.custom_format === "jpeg"
      ) {
        modeTitleKey = "editor.processingEnabledCustomJpeg";
        modeHintKey = "editor.processingEnabledCustomJpegHint";
      } else if (editor.settings.compression_mode === "custom") {
        modeTitleKey = "editor.processingEnabledCustomPng";
        modeHintKey = "editor.processingEnabledHint";
      } else {
        modeTitleKey = "editor.processingEnabled";
        modeHintKey = "editor.processingEnabledHint";
      }
    }
    const modeParams = { quality: editor.settings.jpeg_quality };
    const modeTitle = t(modeTitleKey, modeParams);
    const modeHint = t(modeHintKey, modeParams);
    const lossy = editorCompressionIsLossy();
    refreshEditorCompressionChrome();
    $("editor-mode-title").textContent = modeTitle;
    $("editor-mode-hint").textContent = modeHint;
    $("editor-mode-card").classList.toggle("is-processed", enabled);
    $("editor-mode-card").classList.toggle("is-lossy", lossy);
    $("editor-lossy-badge").hidden = !lossy;
    $("editor-mode-badge").textContent = modeTitle;
    $("editor-mode-badge").classList.toggle("is-processed", enabled);
    $("editor-mode-badge").classList.toggle("is-lossy", lossy);
    const included = editorIncludedCount();
    $("editor-included-count").textContent = t("editor.includedCount", {
      included,
      total: editor.pages.length,
    });
    $("editor-pages-count").textContent = t("editor.pagesCount", {
      included,
      total: editor.pages.length,
    });
    $("editor-apply").disabled = editor.applying || Boolean(validation.error);
    $("editor-reset").disabled = editor.applying;
    $("editor-cancel").disabled = editor.applying;
    updateEditorPageActions();
  }

  function buildEditorThumbContent(thumb, pageIndex) {
    thumb.replaceChildren();
    const cached = editorThumbnailCache.get(pageIndex);
    if (cached && cached.src) {
      const image = el("img");
      image.src = cached.src;
      image.alt = "";
      image.draggable = false;
      thumb.appendChild(image);
      return;
    }
    if (cached && cached.error) {
      const icon = createIcon("circle-x");
      icon.title = t("editor.pageLoadError");
      thumb.appendChild(icon);
      return;
    }
    const key = `${editorThumbnailGeneration}:${pageIndex}`;
    const pending = editorThumbnailPending.has(key);
    thumb.appendChild(
      createIcon(pending ? "loader-circle" : "image", pending ? "icon-spin" : "")
    );
  }

  function updateEditorThumbnailNode(pageIndex) {
    if (!editor) return;
    for (const item of $("editor-page-list").querySelectorAll(".editor-page-item")) {
      if (Number(item.dataset.pageIndex) === pageIndex) {
        const thumb = item.querySelector(".editor-page-thumb");
        if (thumb) buildEditorThumbContent(thumb, pageIndex);
      }
    }
  }

  function renderEditorPageList() {
    if (!editor) return;
    const list = $("editor-page-list");
    const previousScroll = list.scrollTop;
    const fragment = document.createDocumentFragment();
    const coverIndex = editorEffectiveCover();
    let previousChapter;
    editor.order.forEach((pageIndex, position) => {
      const info = editorPageInfo(pageIndex);
      if (!info) return;
      const chapter = info.chapter || null;
      if (chapter !== previousChapter) {
        if (chapter !== null) {
          const heading = el("div", "editor-chapter-heading", chapter);
          heading.setAttribute("role", "presentation");
          heading.title = t("editor.chapterHeadingAria", { name: chapter });
          fragment.appendChild(heading);
        }
        previousChapter = chapter;
      }
      const excluded = editor.excluded.has(pageIndex);
      const selected = editor.selectedIndex === pageIndex;
      const isCover = coverIndex === pageIndex;
      const item = el(
        "div",
        `editor-page-item${selected ? " is-selected" : ""}${excluded ? " is-excluded" : ""}${isCover ? " is-cover" : ""}`
      );
      item.dataset.pageIndex = String(pageIndex);
      item.setAttribute("role", "option");
      item.setAttribute("aria-selected", selected ? "true" : "false");
      item.tabIndex = selected ? 0 : -1;
      item.draggable = !editor.applying;
      const name = info.name;
      let ariaKey = "editor.pageAria";
      if (excluded && isCover) ariaKey = "editor.pageAriaCoverExcluded";
      else if (excluded) ariaKey = "editor.pageAriaExcluded";
      else if (isCover) ariaKey = "editor.pageAriaCover";
      item.setAttribute("aria-label", t(ariaKey, { position: position + 1, name }));
      item.title = t("editor.pageAria", { position: position + 1, name });
      const thumb = el("div", "editor-page-thumb");
      buildEditorThumbContent(thumb, pageIndex);
      const meta = el("div", "editor-page-meta");
      meta.append(
        el("span", "editor-page-position", String(position + 1).padStart(2, "0")),
        el("span", "editor-page-name", name)
      );
      const flags = el("div", "editor-page-flags");
      if (isCover) {
        const flag = el("span", "editor-page-flag is-cover");
        flag.title = t("editor.cover");
        flag.appendChild(createIcon("star"));
        flags.appendChild(flag);
      }
      if (excluded) {
        const flag = el("span", "editor-page-flag is-excluded");
        flag.title = t("editor.excluded");
        flag.appendChild(createIcon("eye-off"));
        flags.appendChild(flag);
      }
      item.append(thumb, meta, flags);
      fragment.appendChild(item);
    });
    list.replaceChildren(fragment);
    list.scrollTop = previousScroll;
    observeEditorThumbnails();
  }

  function observeEditorThumbnails() {
    if (editorThumbnailObserver) {
      editorThumbnailObserver.disconnect();
      editorThumbnailObserver = null;
    }
    if (!editor || typeof IntersectionObserver !== "function") return;
    const list = $("editor-page-list");
    editorThumbnailObserver = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (!entry.isIntersecting || !editor) continue;
          const pageIndex = Number(entry.target.dataset.pageIndex);
          if (!editorThumbnailCache.has(pageIndex)) editorThumbnailQueue.push(pageIndex);
        }
        pumpEditorThumbnailQueue();
      },
      { root: list, rootMargin: "120px 0px 120px 0px", threshold: 0.01 }
    );
    for (const item of list.querySelectorAll(".editor-page-item")) {
      const pageIndex = Number(item.dataset.pageIndex);
      if (!editorThumbnailCache.has(pageIndex)) editorThumbnailObserver.observe(item);
    }
  }

  function pumpEditorThumbnailQueue() {
    if (!editor) return;
    while (editorThumbnailActive < 3 && editorThumbnailQueue.length > 0) {
      const pageIndex = editorThumbnailQueue.shift();
      const key = `${editorThumbnailGeneration}:${pageIndex}`;
      if (
        !editor ||
        editorThumbnailCache.has(pageIndex) ||
        editorThumbnailPending.has(key)
      ) {
        continue;
      }
      editorThumbnailPending.add(key);
      editorThumbnailActive += 1;
      updateEditorThumbnailNode(pageIndex);
      const generation = editorThumbnailGeneration;
      const session = editor;
      void loadEditorThumbnail(generation, session, pageIndex, key).finally(() => {
        editorThumbnailActive = Math.max(0, editorThumbnailActive - 1);
        pumpEditorThumbnailQueue();
      });
    }
  }

  async function loadEditorThumbnail(generation, session, pageIndex, key) {
    try {
      const result = await callApi("get_editor_thumbnail", session.volumeId, pageIndex);
      if (generation !== editorThumbnailGeneration || editor !== session) return;
      if (result && result.ok) {
        editorThumbnailCache.set(pageIndex, { src: result.thumbnail });
      } else {
        editorThumbnailCache.set(pageIndex, { error: true });
        if (!session.thumbnailErrorNotified) {
          session.thumbnailErrorNotified = true;
          showToast("warning", (result && result.error) || t("editor.thumbnailError"));
        }
      }
      updateEditorThumbnailNode(pageIndex);
    } catch (error) {
      if (generation !== editorThumbnailGeneration || editor !== session) return;
      console.error("Komi editor thumbnail failed", error);
      editorThumbnailCache.set(pageIndex, { error: true });
      updateEditorThumbnailNode(pageIndex);
    } finally {
      editorThumbnailPending.delete(key);
    }
  }

  function editorImageData() {
    if (!editor || !editor.preview || editor.preview.pageIndex !== editor.selectedIndex) return null;
    return editor.holdOriginal ? editor.preview.original : editor.preview.processed;
  }

  function renderEditor() {
    if (!editor) return;
    $("editor-title").textContent = editor.title;
    $("editor-title").title = editor.title;
    renderEditorPageList();
    renderEditorStage();
    refreshEditorProcessingMeta();
  }

  function renderEditorStage() {
    if (!editor) return;
    const position = editor.order.indexOf(editor.selectedIndex);
    $("editor-position").textContent = t("editor.position", {
      current: position + 1,
      total: editor.pages.length,
    });
    $("editor-prev").disabled = editor.applying || position <= 0;
    $("editor-next").disabled = editor.applying || position >= editor.order.length - 1;
    updateEditorPageActions();
    renderEditorPreviewArea();
  }

  function updateEditorPageActions() {
    if (!editor) return;
    const page = editor.selectedIndex;
    const excluded = editor.excluded.has(page);
    const isCover = editorEffectiveCover() === page;
    $("editor-cover-label").textContent = t(isCover ? "editor.coverSelected" : "editor.setCover");
    $("editor-cover-button").disabled = editor.applying || excluded || isCover;
    $("editor-cover-button").title = t(editor.isKepub ? "editor.coverHintKepub" : "editor.coverHintCbz");
    $("editor-exclude-label").textContent = t(excluded ? "editor.restore" : "editor.exclude");
    $("editor-exclude-button").title = t(excluded ? "editor.restoreTitle" : "editor.excludeTitle");
    $("editor-exclude-button").disabled = editor.applying;
    $("editor-exclude-icon").className = `icon icon-${excluded ? "eye" : "eye-off"}`;
    $("editor-exclude-button").setAttribute("aria-pressed", excluded ? "true" : "false");
  }

  function renderEditorPreviewArea(options) {
    if (!editor) return;
    const recenter = Boolean(options && options.recenter);
    const data = editorImageData();
    const image = $("editor-image");
    if (data) {
      if (image.src !== data.image) image.src = data.image;
      image.alt = t("editor.imageAlt", { number: editor.selectedIndex + 1 });
      image.hidden = false;
    } else {
      image.removeAttribute("src");
      image.alt = "";
      image.hidden = true;
    }
    const loading = $("editor-loading");
    const loadingText = $("editor-loading-text");
    const loadingIcon = loading.querySelector(".icon");
    if (editor.previewPending) {
      loading.hidden = false;
      loading.classList.toggle("is-inline", Boolean(data));
      loadingIcon.className = "icon icon-loader-circle icon-spin";
      loadingText.textContent = t("editor.previewUpdating");
    } else if (!data && editor.previewError) {
      loading.hidden = false;
      loading.classList.remove("is-inline");
      loadingIcon.className = "icon icon-circle-x";
      loadingText.textContent = editor.previewError;
    } else {
      loading.hidden = true;
      loading.classList.remove("is-inline");
    }
    const info = data || (editor.holdOriginal && editor.preview ? editor.preview.original : null) || (editor.preview ? editor.preview.processed : null);
    if (info) {
      $("editor-preview-info").textContent = t("editor.previewInfo", {
        width: info.width,
        height: info.height,
      });
    } else {
      $("editor-preview-info").textContent = editor.previewError || "";
    }
    const hold = $("editor-hold-original");
    hold.disabled = editor.applying || !data;
    hold.textContent = t(editor.holdOriginal ? "editor.viewingOriginal" : "editor.holdOriginal");
    hold.title = hold.textContent;
    hold.classList.toggle("is-active", editor.holdOriginal);
    $("editor-excluded-overlay").hidden = !editor.excluded.has(editor.selectedIndex);
    applyEditorView({ center: recenter || editor.zoomMode === "fit" });
  }

  function scheduleEditorPreview(options) {
    if (!editor) return;
    const clear = Boolean(options && options.clear);
    const immediate = Boolean(options && options.immediate);
    clearTimeout(editorPreviewTimer);
    editorPreviewTimer = null;
    const session = editor;
    const token = ++editorPreviewToken;
    if (clear) {
      session.preview = null;
      session.previewError = null;
      session.holdOriginal = false;
    }
    const validation = validateEditorProcessing();
    if (validation.error) {
      session.previewPending = false;
      renderEditorPreviewArea();
      return;
    }
    session.previewPending = true;
    session.previewError = null;
    renderEditorPreviewArea();
    editorPreviewTimer = setTimeout(() => {
      editorPreviewTimer = null;
      void requestEditorPreview(session, token);
    }, immediate ? 0 : 180);
  }

  async function requestEditorPreview(session, token) {
    if (!editor || editor !== session || token !== editorPreviewToken) return;
    const pageIndex = session.selectedIndex;
    const settings = Object.assign({}, session.settings);
    let result;
    try {
      result = await callApi("preview_processing", session.volumeId, pageIndex, settings);
    } catch (error) {
      if (!editor || editor !== session || token !== editorPreviewToken) return;
      console.error("Komi editor preview failed", error);
      session.preview = null;
      session.previewPending = false;
      session.previewError = t("editor.previewFailedGeneric");
      renderEditorPreviewArea();
      return;
    }
    // Results for a closed editor, an old parameter set, or an old page are discarded.
    if (!editor || editor !== session || token !== editorPreviewToken) return;
    if (session.selectedIndex !== pageIndex) return;
    if (!result || !result.ok) {
      session.preview = null;
      session.previewPending = false;
      session.previewError = (result && result.error) || t("editor.previewFailedGeneric");
      renderEditorPreviewArea();
      showToast("error", session.previewError, 8000);
      return;
    }
    const pageChanged = !session.preview || session.preview.pageIndex !== pageIndex;
    session.preview = {
      pageIndex,
      original: result.original,
      processed: result.processed,
      processing_enabled: Boolean(result.processing_enabled),
    };
    session.previewPending = false;
    session.previewError = null;
    renderEditorPreviewArea({ recenter: pageChanged });
  }

  function handleEditorProcessingInput(event) {
    if (!editor || editor.applying) return;
    const control = event.target instanceof Element
      ? event.target.closest("[data-processing-field]")
      : null;
    if (!control) return;
    const field = control.dataset.processingField;
    if (!PROCESSING_ALL_FIELDS.includes(field)) return;
    let changed = false;
    if (PROCESSING_TOGGLE_FIELDS.includes(field)) {
      const value = Boolean(control.checked);
      if (Boolean(editor.settings[field]) !== value) {
        editor.settings[field] = value;
        changed = true;
      }
      editor.invalidFields.delete(field);
    } else {
      const raw = String(control.value).trim();
      const value = Number(raw);
      if (raw === "" || !Number.isFinite(value)) {
        if (!editor.invalidFields.has(field)) changed = true;
        editor.invalidFields.add(field);
      } else {
        if (editor.invalidFields.delete(field)) changed = true;
        if (Number(editor.settings[field]) !== value) {
          editor.settings[field] = value;
          changed = true;
        }
      }
    }
    refreshEditorProcessingMeta();
    if (changed && field !== "jpeg_quality") scheduleEditorPreview();
  }

  function resetEditorProcessingField(field) {
    if (!editor || editor.applying || !PROCESSING_ALL_FIELDS.includes(field)) return;
    editor.settings[field] = editor.defaults[field];
    editor.invalidFields.delete(field);
    const control = editorProcessingControl(field);
    if (control) {
      if (PROCESSING_TOGGLE_FIELDS.includes(field)) control.checked = Boolean(editor.settings[field]);
      else control.value = String(editor.settings[field]);
    }
    refreshEditorProcessingMeta();
    if (field !== "jpeg_quality") scheduleEditorPreview();
  }

  function handleEditorCompressionChange(event) {
    if (!editor || editor.applying) return;
    const control = event.target;
    if (!(control instanceof HTMLInputElement) || !control.checked) return;
    if (control.name === "compression-mode" && COMPRESSION_MODES.includes(control.value)) {
      editor.settings.compression_mode = control.value;
    } else if (
      control.name === "compression-format" &&
      COMPRESSION_FORMATS.includes(control.value)
    ) {
      editor.settings.custom_format = control.value;
    } else {
      return;
    }
    refreshEditorProcessingMeta();
  }

  function resetEditorCompression() {
    if (!editor || editor.applying) return;
    editor.settings.compression_mode = editor.defaults.compression_mode;
    editor.settings.custom_format = editor.defaults.custom_format;
    editor.settings.jpeg_quality = editor.defaults.jpeg_quality;
    const quality = editorProcessingControl("jpeg_quality");
    if (quality) quality.value = String(editor.settings.jpeg_quality);
    editor.invalidFields.delete("jpeg_quality");
    syncEditorCompressionControls();
    refreshEditorProcessingMeta();
  }

  function focusEditorPageItem(pageIndex) {
    if (!editor) return;
    const item = $("editor-page-list").querySelector(
      `.editor-page-item[data-page-index="${pageIndex}"]`
    );
    if (!item) return;
    item.focus({ preventScroll: true });
    if (typeof item.scrollIntoView === "function") {
      item.scrollIntoView({ block: "nearest" });
    }
  }

  function selectEditorPage(pageIndex, options) {
    if (!editor || editor.applying) return;
    if (!editor.order.includes(pageIndex)) return;
    if (editor.selectedIndex === pageIndex) {
      if (options && options.focus) focusEditorPageItem(pageIndex);
      return;
    }
    editor.selectedIndex = pageIndex;
    editor.holdOriginal = false;
    editor.preview = null;
    editor.previewError = null;
    renderEditorPageList();
    renderEditorStage();
    if (options && options.focus) focusEditorPageItem(pageIndex);
    scheduleEditorPreview({ clear: true, immediate: true });
  }

  function moveEditorSelection(delta) {
    if (!editor) return;
    const position = editor.order.indexOf(editor.selectedIndex);
    const next = Math.max(0, Math.min(editor.order.length - 1, position + delta));
    if (next >= 0 && next !== position) {
      selectEditorPage(editor.order[next], { focus: true });
    }
  }

  function toggleSelectedPageExcluded() {
    if (!editor || editor.applying) return;
    const page = editor.selectedIndex;
    if (editor.excluded.has(page)) {
      editor.excluded.delete(page);
      renderEditorPageList();
      renderEditorStage();
      refreshEditorProcessingMeta();
      showToast("info", t("editor.pageRestored", { page: page + 1 }), 2600);
      return;
    }
    if (editorIncludedCount() <= 1) {
      showToast("warning", t("editor.error.no_pages_included"));
      return;
    }
    editor.excluded.add(page);
    if (editor.cover === page) editor.cover = null;
    editor.holdOriginal = false;
    renderEditorPageList();
    renderEditorStage();
    refreshEditorProcessingMeta();
    showToast("info", t("editor.pageExcluded", { page: page + 1 }), 2600);
  }

  function setSelectedEditorCover() {
    if (!editor || editor.applying) return;
    const page = editor.selectedIndex;
    if (editor.excluded.has(page) || editorEffectiveCover() === page) return;
    editor.cover = page;
    renderEditorPageList();
    updateEditorPageActions();
    refreshEditorProcessingMeta();
    showToast("info", t("editor.coverSet", { page: page + 1 }), 2600);
  }

  function moveEditorPage(pageIndex, targetPosition) {
    if (!editor || editor.applying) return;
    const from = editor.order.indexOf(pageIndex);
    const to = Math.max(0, Math.min(editor.order.length - 1, targetPosition));
    if (from < 0 || from === to) return;
    editor.order.splice(from, 1);
    editor.order.splice(to, 0, pageIndex);
    renderEditorPageList();
    renderEditorStage();
    refreshEditorProcessingMeta();
  }

  function clearEditorPageDropMarkers() {
    for (const item of $("editor-page-list").querySelectorAll(".editor-page-item")) {
      item.classList.remove("drag-above", "drag-below");
    }
  }

  function stopEditorPageDrag() {
    const dragged = editorDragPage;
    editorDragPage = null;
    editorDropTarget = null;
    clearEditorPageDropMarkers();
    if (!editor) return;
    for (const item of $("editor-page-list").querySelectorAll(".editor-page-item.is-dragging")) {
      item.classList.remove("is-dragging");
    }
    return dragged;
  }

  function onEditorPageClick(event) {
    if (!editor || editor.applying || !(event.target instanceof Element)) return;
    const item = event.target.closest(".editor-page-item");
    if (!item) return;
    selectEditorPage(Number(item.dataset.pageIndex), { focus: true });
  }

  function onEditorPageKeydown(event) {
    if (!editor || editor.applying || !(event.target instanceof Element)) return;
    const item = event.target.closest(".editor-page-item");
    if (!item) return;
    const pageIndex = Number(item.dataset.pageIndex);
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      event.stopPropagation();
      selectEditorPage(pageIndex, { focus: true });
      return;
    }
    if (event.altKey && (event.key === "ArrowUp" || event.key === "ArrowDown")) {
      event.preventDefault();
      event.stopPropagation();
      const direction = event.key === "ArrowUp" ? -1 : 1;
      const position = editor.order.indexOf(pageIndex);
      moveEditorPage(pageIndex, position + direction);
      focusEditorPageItem(pageIndex);
      return;
    }
    if (!event.altKey && ["ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) {
      event.preventDefault();
      event.stopPropagation();
      const position = editor.order.indexOf(editor.selectedIndex);
      let next = position;
      if (event.key === "ArrowUp") next = Math.max(0, position - 1);
      else if (event.key === "ArrowDown") next = Math.min(editor.order.length - 1, position + 1);
      else if (event.key === "Home") next = 0;
      else if (event.key === "End") next = editor.order.length - 1;
      selectEditorPage(editor.order[next], { focus: true });
    }
  }

  function resetEditorDraft() {
    if (!editor || editor.applying) return;
    editor.order = editor.pages.map((page) => page.index);
    editor.excluded = new Set();
    editor.cover = null;
    editor.settings = Object.assign({}, editor.defaults);
    editor.invalidFields = new Set();
    editor.selectedIndex = editor.order[0];
    editor.zoomMode = "fit";
    editor.zoomScale = 1;
    editor.currentScale = 1;
    editor.panX = 0;
    editor.panY = 0;
    editor.holdOriginal = false;
    syncEditorControls();
    renderEditor();
    scheduleEditorPreview({ clear: true, immediate: true });
    $("editor-page-list").scrollTop = 0;
    $("editor-viewport").focus({ preventScroll: true });
    showToast("info", t("editor.draftRestored"), 2600);
  }

  async function applyEditorChanges() {
    if (!editor || editor.applying) return;
    const validation = validateEditorProcessing();
    if (validation.error) {
      showToast("warning", validation.error);
      return;
    }
    const session = editor;
    session.applying = true;
    session.holdOriginal = false;
    updateEditorPageActions();
    renderEditorStage();
    refreshEditorProcessingMeta();
    try {
      const result = await callApi("apply_volume_editor", session.volumeId, {
        page_order: session.order.slice(),
        excluded: Array.from(session.excluded),
        cover: session.cover,
        processing: Object.assign({}, session.settings),
      });
      if (editor !== session) return;
      if (!result || !result.ok) {
        session.applying = false;
        updateEditorPageActions();
        renderEditorStage();
        refreshEditorProcessingMeta();
        showToast(
          "error",
          t("editor.applyFailed", {
            message: (result && result.error) || t("error.actionFailed"),
          }),
          8000
        );
        return;
      }
      closeEditorSession({ restoreFocus: false });
      if (result.state) applyState(result.state);
      const row = findRow(session.volumeId);
      const editButton = row ? row.querySelector(".row-edit") : null;
      if (editButton && !editButton.disabled) editButton.focus({ preventScroll: true });
    } catch (error) {
      if (editor !== session) return;
      session.applying = false;
      updateEditorPageActions();
      renderEditorStage();
      refreshEditorProcessingMeta();
      handleBridgeError(error, "apply_volume_editor");
    }
  }

  function refreshEditorAfterState(previousLanguage) {
    if (!editor) return;
    if (previousLanguage !== state.settings.ui_language) {
      syncEditorControls();
      renderEditor();
    } else {
      renderEditorPreviewArea();
    }
  }

  // Editor zoom, pan, and hold-to-view-original

  function getEditorFitScale(data) {
    const viewport = $("editor-viewport");
    const width = Math.max(1, viewport.clientWidth - 20);
    const height = Math.max(1, viewport.clientHeight - 20);
    return Math.max(0.02, Math.min(width / data.preview_width, height / data.preview_height));
  }

  function editorScaleFor(data) {
    if (!editor) return 1;
    if (editor.zoomMode === "fit") return getEditorFitScale(data);
    if (editor.zoomMode === "actual") return 1;
    return editor.zoomScale;
  }

  function centerEditorPan(data, scale) {
    const viewport = $("editor-viewport");
    const width = data.preview_width * scale;
    const height = data.preview_height * scale;
    editor.panX = width <= viewport.clientWidth ? (viewport.clientWidth - width) / 2 : 0;
    editor.panY = height <= viewport.clientHeight ? (viewport.clientHeight - height) / 2 : 0;
  }

  function clampEditorPan(data, scale) {
    const viewport = $("editor-viewport");
    const width = data.preview_width * scale;
    const height = data.preview_height * scale;
    editor.panX = width <= viewport.clientWidth
      ? (viewport.clientWidth - width) / 2
      : Math.min(0, Math.max(viewport.clientWidth - width, editor.panX));
    editor.panY = height <= viewport.clientHeight
      ? (viewport.clientHeight - height) / 2
      : Math.min(0, Math.max(viewport.clientHeight - height, editor.panY));
  }

  function applyEditorView(options) {
    if (!editor) return;
    const data = editorImageData();
    const canvas = $("editor-canvas");
    if (!data) {
      canvas.style.transform = "";
      $("editor-zoom-label").textContent = "—";
      $("editor-zoom-label").title = "";
      return;
    }
    const scale = editorScaleFor(data);
    if (options && options.center) centerEditorPan(data, scale);
    else clampEditorPan(data, scale);
    editor.currentScale = scale;
    canvas.style.width = `${data.preview_width}px`;
    canvas.style.height = `${data.preview_height}px`;
    canvas.style.transform = `translate(${editor.panX}px, ${editor.panY}px) scale(${scale})`;
    $("editor-zoom-label").textContent = `${Math.round(scale * 100)}%`;
    $("editor-zoom-label").title = t("editor.zoomLabel", { percent: Math.round(scale * 100) });
    $("editor-zoom-fit").classList.toggle("is-active", editor.zoomMode === "fit");
    $("editor-zoom-100").classList.toggle("is-active", editor.zoomMode === "actual");
    $("editor-zoom-fit").setAttribute("aria-pressed", editor.zoomMode === "fit" ? "true" : "false");
    $("editor-zoom-100").setAttribute("aria-pressed", editor.zoomMode === "actual" ? "true" : "false");
  }

  function setEditorZoom(mode, value, anchor) {
    if (!editor) return;
    const data = editorImageData();
    if (!data) return;
    const viewport = $("editor-viewport");
    const oldScale = editor.currentScale || editorScaleFor(data);
    const ax = anchor ? anchor.x : viewport.clientWidth / 2;
    const ay = anchor ? anchor.y : viewport.clientHeight / 2;
    const imageX = (ax - editor.panX) / oldScale;
    const imageY = (ay - editor.panY) / oldScale;
    editor.zoomMode = mode;
    if (mode === "fit") editor.zoomScale = getEditorFitScale(data);
    else if (mode === "actual") editor.zoomScale = 1;
    else editor.zoomScale = Math.max(0.05, Math.min(8, Number(value) || oldScale));
    const scale = editorScaleFor(data);
    if (mode === "fit") {
      centerEditorPan(data, scale);
    } else {
      editor.panX = ax - imageX * scale;
      editor.panY = ay - imageY * scale;
      if (mode === "actual") {
        const width = data.preview_width;
        const height = data.preview_height;
        editor.panX = width <= viewport.clientWidth ? (viewport.clientWidth - width) / 2 : editor.panX;
        editor.panY = height <= viewport.clientHeight ? (viewport.clientHeight - height) / 2 : editor.panY;
      }
      clampEditorPan(data, scale);
    }
    applyEditorView();
  }

  function zoomEditorBy(factor) {
    if (!editor || !editorImageData()) return;
    const current = editor.currentScale || editorScaleFor(editorImageData());
    setEditorZoom("custom", current * factor);
  }

  function setEditorHoldOriginal(active) {
    if (!editor) return;
    const next = Boolean(active) && Boolean(editorImageData());
    if (editor.holdOriginal === next) return;
    editor.holdOriginal = next;
    renderEditorPreviewArea({ recenter: true });
  }

  function onEditorViewportWheel(event) {
    if (!editor || !editorImageData()) return;
    event.preventDefault();
    if (event.ctrlKey || event.metaKey) {
      const rect = $("editor-viewport").getBoundingClientRect();
      const factor = Math.exp(-event.deltaY * 0.0015);
      const current = editor.currentScale || editorScaleFor(editorImageData());
      setEditorZoom("custom", current * factor, {
        x: event.clientX - rect.left,
        y: event.clientY - rect.top,
      });
      return;
    }
    editor.panX -= event.deltaX;
    editor.panY -= event.deltaY;
    applyEditorView();
  }

  function onEditorViewportPointerDown(event) {
    if (!editor || editor.applying || !editorImageData() || event.button !== 0) return;
    const viewport = $("editor-viewport");
    editor.panPointer = {
      id: event.pointerId,
      x: event.clientX,
      y: event.clientY,
      panX: editor.panX,
      panY: editor.panY,
    };
    viewport.classList.add("is-panning");
    try {
      viewport.setPointerCapture(event.pointerId);
    } catch (error) {
      // Pointer capture is an enhancement; events still work while over the viewport.
    }
    event.preventDefault();
  }

  function onEditorViewportPointerMove(event) {
    if (!editor || !editor.panPointer || editor.panPointer.id !== event.pointerId) return;
    const data = editorImageData();
    if (!data) return;
    editor.panX = editor.panPointer.panX + (event.clientX - editor.panPointer.x);
    editor.panY = editor.panPointer.panY + (event.clientY - editor.panPointer.y);
    clampEditorPan(data, editor.currentScale || editorScaleFor(data));
    applyEditorView();
  }

  function endEditorPan(event) {
    if (!editor || !editor.panPointer) return;
    if (event && event.pointerId !== undefined && editor.panPointer.id !== event.pointerId) return;
    const viewport = $("editor-viewport");
    const id = editor.panPointer.id;
    editor.panPointer = null;
    viewport.classList.remove("is-panning");
    try {
      if (viewport.hasPointerCapture(id)) viewport.releasePointerCapture(id);
    } catch (error) {
      // Capture may already have been released by the browser.
    }
  }

  function onEditorViewportDoubleClick() {
    if (!editor || !editorImageData()) return;
    setEditorZoom(editor.zoomMode === "actual" ? "fit" : "actual");
  }

  function onEditorKeydown(event) {
    if (!editor || event.defaultPrevented) return;
    const target = event.target instanceof Element ? event.target : null;
    const typing = target
      ? target.closest("input, select, textarea, [contenteditable='true']")
      : null;
    if (event.key === "Escape") {
      if (typing) {
        typing.blur();
        return;
      }
      event.preventDefault();
      cancelEditorSession();
      return;
    }
    if (typing) return;
    const onButton = target ? target.closest("button") : null;
    if (onButton && (event.key === " " || event.key === "Enter")) return;
    const onPageItem = target ? target.closest(".editor-page-item") : null;
    if (event.key === " " && !onPageItem) {
      event.preventDefault();
      if (!event.repeat) setEditorHoldOriginal(true);
      return;
    }
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key === "ArrowLeft" || event.key === "PageUp") {
      event.preventDefault();
      moveEditorSelection(-1);
    } else if (event.key === "ArrowRight" || event.key === "PageDown") {
      event.preventDefault();
      moveEditorSelection(1);
    } else if (event.key === "Home") {
      event.preventDefault();
      selectEditorPage(editor.order[0], { focus: true });
    } else if (event.key === "End") {
      event.preventDefault();
      selectEditorPage(editor.order[editor.order.length - 1], { focus: true });
    } else if (event.key === "+" || event.key === "=") {
      event.preventDefault();
      zoomEditorBy(1.2);
    } else if (event.key === "-" || event.key === "_") {
      event.preventDefault();
      zoomEditorBy(1 / 1.2);
    } else if (event.key === "0") {
      event.preventDefault();
      setEditorZoom("fit");
    } else if (event.key === "1") {
      event.preventDefault();
      setEditorZoom("actual");
    }
  }

  function onEditorKeyup(event) {
    if (editor && event.key === " ") setEditorHoldOriginal(false);
  }

  function onEditorPageDragStart(event) {
    const item = event.target instanceof Element ? event.target.closest(".editor-page-item") : null;
    if (!item || !editor || editor.applying) {
      event.preventDefault();
      return;
    }
    editorDragPage = Number(item.dataset.pageIndex);
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", `komi-page-${editorDragPage}`);
    setTimeout(() => {
      if (!editor || editorDragPage === null) return;
      const dragged = $("editor-page-list").querySelector(
        `.editor-page-item[data-page-index="${editorDragPage}"]`
      );
      if (dragged) dragged.classList.add("is-dragging");
    }, 0);
  }

  function onEditorPageDragOver(event) {
    if (editorDragPage === null || !editor || editor.applying) return;
    event.preventDefault();
    event.stopPropagation();
    event.dataTransfer.dropEffect = "move";
    clearEditorPageDropMarkers();
    const target = event.target instanceof Element ? event.target.closest(".editor-page-item") : null;
    if (target && Number(target.dataset.pageIndex) !== editorDragPage) {
      const rect = target.getBoundingClientRect();
      const before = event.clientY < rect.top + rect.height / 2;
      target.classList.add(before ? "drag-above" : "drag-below");
      editorDropTarget = { pageIndex: Number(target.dataset.pageIndex), before };
    } else {
      editorDropTarget = null;
    }
  }

  function onEditorPageDrop(event) {
    if (editorDragPage === null || !editor || editor.applying) return;
    event.preventDefault();
    event.stopPropagation();
    const dragged = editorDragPage;
    const target = editorDropTarget;
    stopEditorPageDrag();
    if (!target || target.pageIndex === dragged) return;
    const working = editor.order.filter((index) => index !== dragged);
    let index = working.indexOf(target.pageIndex);
    if (index < 0) return;
    if (!target.before) index += 1;
    working.splice(index, 0, dragged);
    if (working.join(",") === editor.order.join(",")) return;
    editor.order = working;
    renderEditorPageList();
    renderEditorStage();
    refreshEditorProcessingMeta();
    focusEditorPageItem(dragged);
  }

  function onEditorPageDragEnd() {
    stopEditorPageDrag();
  }

  function bindEditorUi() {
    $("editor-view").addEventListener("keydown", onEditorKeydown);
    $("editor-view").addEventListener("keyup", onEditorKeyup);
    $("editor-prev").addEventListener("click", () => moveEditorSelection(-1));
    $("editor-next").addEventListener("click", () => moveEditorSelection(1));
    $("editor-zoom-out").addEventListener("click", () => zoomEditorBy(1 / 1.2));
    $("editor-zoom-in").addEventListener("click", () => zoomEditorBy(1.2));
    $("editor-zoom-fit").addEventListener("click", () => setEditorZoom("fit"));
    $("editor-zoom-100").addEventListener("click", () => setEditorZoom("actual"));
    $("editor-cover-button").addEventListener("click", setSelectedEditorCover);
    $("editor-exclude-button").addEventListener("click", toggleSelectedPageExcluded);
    $("editor-reset").addEventListener("click", resetEditorDraft);
    $("editor-cancel").addEventListener("click", cancelEditorSession);
    $("editor-apply").addEventListener("click", applyEditorChanges);
    for (const control of document.querySelectorAll("#editor-view [data-processing-field]")) {
      if (PROCESSING_TOGGLE_FIELDS.includes(control.dataset.processingField)) {
        control.addEventListener("change", handleEditorProcessingInput);
      } else {
        control.addEventListener("input", handleEditorProcessingInput);
        control.addEventListener("change", handleEditorProcessingInput);
      }
    }
    for (const button of document.querySelectorAll("#editor-view [data-reset-field]")) {
      button.addEventListener("click", () => resetEditorProcessingField(button.dataset.resetField));
    }
    for (const radio of document.querySelectorAll(
      '#editor-view input[name="compression-mode"], #editor-view input[name="compression-format"]'
    )) {
      radio.addEventListener("change", handleEditorCompressionChange);
    }
    $("editor-reset-compression").addEventListener("click", resetEditorCompression);
    const list = $("editor-page-list");
    list.addEventListener("click", onEditorPageClick);
    list.addEventListener("keydown", onEditorPageKeydown);
    list.addEventListener("dragstart", onEditorPageDragStart);
    list.addEventListener("dragover", onEditorPageDragOver);
    list.addEventListener("drop", onEditorPageDrop);
    list.addEventListener("dragend", onEditorPageDragEnd);
    list.addEventListener("dragleave", (event) => {
      if (editorDragPage === null) return;
      if (event.relatedTarget instanceof Node && list.contains(event.relatedTarget)) return;
      editorDropTarget = null;
      clearEditorPageDropMarkers();
    });

    const viewport = $("editor-viewport");
    viewport.addEventListener("wheel", onEditorViewportWheel, { passive: false });
    viewport.addEventListener("pointerdown", onEditorViewportPointerDown);
    viewport.addEventListener("pointermove", onEditorViewportPointerMove);
    viewport.addEventListener("pointerup", endEditorPan);
    viewport.addEventListener("pointercancel", endEditorPan);
    viewport.addEventListener("lostpointercapture", endEditorPan);
    viewport.addEventListener("dblclick", onEditorViewportDoubleClick);

    const hold = $("editor-hold-original");
    hold.addEventListener("pointerdown", (event) => {
      if (hold.disabled || event.button !== 0) return;
      setEditorHoldOriginal(true);
      try {
        hold.setPointerCapture(event.pointerId);
      } catch (error) {
        // Capture is optional; pointerup still releases the hold.
      }
      event.preventDefault();
    });
    for (const name of ["pointerup", "pointercancel", "lostpointercapture"]) {
      hold.addEventListener(name, () => setEditorHoldOriginal(false));
    }
    hold.addEventListener("keydown", (event) => {
      if ((event.key === " " || event.key === "Enter") && !hold.disabled) {
        event.preventDefault();
        event.stopPropagation();
        setEditorHoldOriginal(true);
      }
    });
    hold.addEventListener("keyup", (event) => {
      if (event.key === " " || event.key === "Enter") {
        event.preventDefault();
        event.stopPropagation();
        setEditorHoldOriginal(false);
      }
    });
    window.addEventListener("blur", () => {
      if (!editor) return;
      setEditorHoldOriginal(false);
      endEditorPan();
    });
    if (typeof ResizeObserver === "function") {
      editorResizeObserver = new ResizeObserver(() => {
        if (editor && editorImageData()) {
          applyEditorView({ center: editor.zoomMode === "fit" });
        }
      });
      editorResizeObserver.observe(viewport);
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
    $("ui-language-select").addEventListener("change", () => {
      sendSetting("ui_language", $("ui-language-select").value);
    });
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
    bindCopyDialog();
    bindImportChoiceDialog();
    bindEditorUi();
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
      if (!isStateObject(initial)) throw new Error(t("error.invalidInitialState"));
      applyState(initial);
      eventCursor = 0;
      schedulePoll(20);
    } catch (error) {
      console.error("Komi initial state could not be loaded", error);
      showToast("error", t("error.initialState"));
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
