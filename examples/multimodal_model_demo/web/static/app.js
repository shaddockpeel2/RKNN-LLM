const state = {
  messages: [],
  pendingImage: null,
  pendingPreviewUrl: null,
  busy: false,
  voiceBusy: false,
  voiceRequest: null,
  serviceReady: false,
  asr: {
    enabled: false,
    ready: false,
    listening: false,
    mode: "disabled",
    text: "",
    error: "",
  },
};

const elements = {
  conversation: document.querySelector("#conversation"),
  welcome: document.querySelector("#welcome-card"),
  form: document.querySelector("#chat-form"),
  input: document.querySelector("#message-input"),
  imageInput: document.querySelector("#image-input"),
  send: document.querySelector("#send-button"),
  voiceButton: document.querySelector("#voice-button"),
  voiceTranscript: document.querySelector("#voice-transcript"),
  voiceTranscriptLabel: document.querySelector("#voice-transcript-label"),
  voiceTranscriptText: document.querySelector("#voice-transcript-text"),
  preview: document.querySelector("#attachment-preview"),
  previewImage: document.querySelector("#attachment-image"),
  previewName: document.querySelector("#attachment-name"),
  removeImage: document.querySelector("#remove-attachment"),
  newChat: document.querySelector("#new-chat"),
  topStatus: document.querySelector("#top-status"),
  topStatusDot: document.querySelector("#top-status-dot"),
  sidebarStatus: document.querySelector("#sidebar-status"),
  sidebarStatusDot: document.querySelector("#sidebar-status-dot"),
};

function setStatus(kind, label) {
  const statusClass = kind === "ready" ? "ready" : kind === "busy" ? "busy" : "error";
  for (const dot of [elements.topStatusDot, elements.sidebarStatusDot]) {
    dot.className = `status-dot ${statusClass}`;
  }
  elements.topStatus.textContent = label;
  elements.sidebarStatus.textContent = label;
}

function applyAsrStatus(data) {
  if (!data) {
    return;
  }
  if (Object.prototype.hasOwnProperty.call(data, "enabled")) {
    state.asr.enabled = Boolean(data.enabled);
  }
  if (Object.prototype.hasOwnProperty.call(data, "ready")) {
    state.asr.ready = Boolean(data.ready);
  }
  if (Object.prototype.hasOwnProperty.call(data, "listening")) {
    state.asr.listening = Boolean(data.listening);
  }
  if (Object.prototype.hasOwnProperty.call(data, "mode")) {
    state.asr.mode = data.mode;
  }
  state.asr.error = data.error || state.asr.error;
  if (data.ready && !data.error) {
    state.asr.error = "";
  }
  updateVoiceUi();
}

function updateVoiceUi() {
  const asr = state.asr;
  const canStart = asr.enabled && asr.ready && !state.busy && !state.voiceBusy;
  const canStop = asr.mode === "manual_input" || asr.mode === "capture_command";
  elements.voiceButton.disabled = !canStart && !canStop;
  elements.voiceButton.classList.toggle("listening", canStop);

  if (!asr.enabled) {
    elements.voiceButton.title = "语音输入未启用";
    elements.voiceButton.setAttribute("aria-label", "语音输入未启用");
    elements.voiceTranscript.hidden = true;
    return;
  }
  if (canStop) {
    elements.voiceButton.title = "停止语音输入";
    elements.voiceButton.setAttribute("aria-label", "停止语音输入");
    elements.voiceTranscript.hidden = false;
    elements.voiceTranscriptLabel.textContent = asr.mode === "capture_command" ? "正在听指令" : "正在听";
    return;
  }
  if (state.voiceBusy) {
    elements.voiceButton.title = "语音指令处理中";
    elements.voiceButton.setAttribute("aria-label", elements.voiceButton.title);
    elements.voiceTranscript.hidden = false;
    elements.voiceTranscriptLabel.textContent = "已识别，自动发送中";
    return;
  }
  if (asr.mode === "wait_wake") {
    elements.voiceButton.title = "跳过唤醒词，直接语音输入";
    elements.voiceButton.setAttribute("aria-label", elements.voiceButton.title);
    elements.voiceTranscript.hidden = !asr.text && !asr.error;
    elements.voiceTranscriptLabel.textContent = "等待唤醒词";
    return;
  }
  elements.voiceButton.title = asr.ready ? "开始语音输入" : "语音模型加载中";
  elements.voiceButton.setAttribute("aria-label", elements.voiceButton.title);
  elements.voiceTranscript.hidden = !asr.text && !asr.error;
  elements.voiceTranscriptLabel.textContent = asr.error || (asr.ready ? "语音输入" : "语音模型加载中");
}

function clearVoiceTranscript() {
  state.asr.text = "";
  state.asr.error = "";
  elements.voiceTranscriptText.textContent = "";
  elements.voiceTranscript.hidden = true;
  updateVoiceUi();
}

function messageIcon(role) {
  if (role === "user") {
    return `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><circle cx="12" cy="8" r="3.2" stroke="currentColor" stroke-width="1.7"/><path d="M5.5 19c.8-3 3-4.6 6.5-4.6s5.7 1.6 6.5 4.6" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/></svg>`;
  }
  return `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M6 15.2 9.8 6l3.1 6.7L15.7 5l3.7 10.2" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/><path d="M5.5 18.2h13" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/></svg>`;
}

function typingMarkup() {
  return `<span class="typing-dots" aria-label="正在生成"><span></span><span></span><span></span></span>`;
}

function createMessage(message) {
  const row = document.createElement("article");
  row.className = `message-row ${message.role}${message.voice ? " voice-message" : ""}`;

  const avatar = document.createElement("div");
  avatar.className = `message-avatar ${message.role === "user" ? "user-avatar" : ""}`;
  avatar.innerHTML = messageIcon(message.role);

  const content = document.createElement("div");
  content.className = "message-content";

  const bubble = document.createElement("div");
  bubble.className = "message-bubble";

  if (message.imageUrl) {
    const image = document.createElement("img");
    image.className = "message-image";
    image.src = message.imageUrl;
    image.alt = "用户上传的图片";
    bubble.append(image);
  }

  const text = document.createElement("span");
  text.className = "message-text";
  if (message.text) {
    text.textContent = message.text;
  } else if (message.role === "assistant" && message.pending) {
    text.innerHTML = typingMarkup();
  }
  bubble.append(text);
  content.append(bubble);

  const time = document.createElement("span");
  time.className = "message-time";
  time.textContent = message.voice
    ? (message.pending ? "语音指令处理中" : "语音指令")
    : (message.role === "user" ? "刚刚" : "本地模型");
  content.append(time);

  if (message.role === "user") {
    row.append(content, avatar);
  } else {
    row.append(avatar, content);
  }

  return { row, text, time };
}

function renderMessages() {
  elements.conversation.replaceChildren();
  if (!state.messages.length) {
    elements.conversation.append(elements.welcome);
    return;
  }

  const list = document.createElement("div");
  list.className = "message-list";
  for (const message of state.messages) {
    const rendered = createMessage(message);
    message.dom = rendered;
    list.append(rendered.row);
  }
  elements.conversation.append(list);
  elements.conversation.scrollTop = elements.conversation.scrollHeight;
}

function clearPendingImage() {
  if (state.pendingPreviewUrl) {
    URL.revokeObjectURL(state.pendingPreviewUrl);
  }
  state.pendingImage = null;
  state.pendingPreviewUrl = null;
  elements.imageInput.value = "";
  elements.preview.hidden = true;
  elements.previewImage.removeAttribute("src");
  elements.previewName.textContent = "已选择图片";
}

function resetLocalConversation() {
  for (const message of state.messages) {
    if (message.imageUrl) {
      URL.revokeObjectURL(message.imageUrl);
    }
  }
  state.messages = [];
  renderMessages();
}

function resizeInput() {
  elements.input.style.height = "auto";
  elements.input.style.height = `${Math.min(elements.input.scrollHeight, 140)}px`;
}

async function refreshHealth() {
  try {
    const response = await fetch("/healthz", { cache: "no-store" });
    const data = await response.json();
    state.serviceReady = Boolean(data.model_loaded);
    applyAsrStatus(data.asr);
    if (state.busy) {
      setStatus("busy", "正在生成");
    } else if (state.serviceReady) {
      setStatus("ready", "模型在线");
    } else {
      setStatus("error", "模型未连接");
    }
  } catch (error) {
    state.serviceReady = false;
    setStatus("error", "服务未连接");
  }
}

async function resetRemoteConversation() {
  try {
    const response = await fetch("/api/reset", { method: "POST" });
    if (!response.ok) {
      throw new Error("reset failed");
    }
    state.serviceReady = true;
    if (!state.busy) {
      setStatus("ready", "模型在线");
    }
  } catch (error) {
    state.serviceReady = false;
    if (!state.busy) {
      setStatus("error", "模型未连接");
    }
  }
}

function parseSseBlock(block) {
  let eventName = "message";
  let data = "";
  for (const line of block.split(/\r?\n/)) {
    if (line.startsWith("event:")) {
      eventName = line.slice(6).trim();
    } else if (line.startsWith("data:")) {
      data += line.slice(5).trim();
    }
  }
  if (!data) {
    return { eventName, data: {} };
  }
  try {
    return { eventName, data: JSON.parse(data) };
  } catch (error) {
    return { eventName: "error", data: { message: "服务返回了无法解析的内容" } };
  }
}

async function consumeSse(response, onEvent) {
  if (!response.body) {
    throw new Error("浏览器不支持流式响应");
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let finished = false;

  while (!finished) {
    const { value, done } = await reader.read();
    buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
    let boundary = buffer.indexOf("\n\n");
    while (boundary !== -1) {
      const block = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      const parsed = parseSseBlock(block);
      await onEvent(parsed.eventName, parsed.data);
      if (parsed.eventName === "done" || parsed.eventName === "error") {
        finished = true;
        break;
      }
      boundary = buffer.indexOf("\n\n");
    }
    if (done) {
      break;
    }
  }
  if (!finished) {
    throw new Error("流式连接意外断开");
  }
}

function startVoiceRequest(text) {
  const userMessage = { role: "user", text, pending: false, voice: true };
  const assistantMessage = { role: "assistant", text: "", pending: true, voice: true };
  state.messages.push(userMessage, assistantMessage);
  state.voiceRequest = { userMessage, assistantMessage };
  state.voiceBusy = true;
  elements.send.disabled = true;
  renderMessages();
  setStatus("busy", "正在处理语音指令");
  updateVoiceUi();
}

function handleVoiceToken(text) {
  if (!state.voiceRequest) {
    return;
  }
  const { assistantMessage } = state.voiceRequest;
  assistantMessage.pending = false;
  assistantMessage.text += text || "";
  if (assistantMessage.dom) {
    assistantMessage.dom.text.textContent = assistantMessage.text;
  }
  elements.conversation.scrollTop = elements.conversation.scrollHeight;
}

function finishVoiceRequest(message = "") {
  if (state.voiceRequest) {
    const { assistantMessage } = state.voiceRequest;
    assistantMessage.pending = false;
    if (message && !assistantMessage.text) {
      assistantMessage.text = message;
    }
    if (assistantMessage.dom) {
      assistantMessage.dom.text.textContent = assistantMessage.text;
      assistantMessage.dom.time.textContent = "语音指令";
    }
  }
  state.voiceBusy = false;
  state.voiceRequest = null;
  elements.send.disabled = state.busy;
  updateVoiceUi();
  if (!state.busy) {
    setStatus("ready", "模型在线");
  }
}

function handleAsrEvent(eventName, data) {
  if (eventName === "asr_status") {
    applyAsrStatus(data);
    return;
  }
  if (eventName === "asr_error") {
    state.asr.error = data.message || "语音识别失败";
    state.asr.listening = false;
    updateVoiceUi();
    setStatus("error", state.asr.error);
    return;
  }
  if (eventName === "asr_partial") {
    state.asr.text = data.text || "";
    elements.voiceTranscriptText.textContent = state.asr.text;
    elements.voiceTranscript.hidden = false;
    updateVoiceUi();
    return;
  }
  if (eventName === "asr_final") {
    const text = (data.text || "").trim();
    state.asr.text = text;
    elements.voiceTranscriptText.textContent = text;
    elements.voiceTranscript.hidden = !text;
    if (data.source === "manual" && text) {
      elements.input.value = text;
      resizeInput();
      elements.input.focus();
    } else if (data.source === "wake" && text) {
      startVoiceRequest(text);
    }
    updateVoiceUi();
    return;
  }
  if (eventName === "voice_token") {
    handleVoiceToken(data.text || "");
    return;
  }
  if (eventName === "voice_busy") {
    state.asr.error = data.message || "模型正在回答，请稍后再说";
    finishVoiceRequest(state.asr.error);
    updateVoiceUi();
    return;
  }
  if (eventName === "voice_error") {
    state.asr.error = data.message || "语音请求失败";
    finishVoiceRequest(state.asr.error);
    updateVoiceUi();
    return;
  }
  if (eventName === "voice_done") {
    finishVoiceRequest();
  }
}

function connectAsrStream() {
  const source = new EventSource("/api/asr/stream");
  for (const eventName of ["asr_status", "asr_partial", "asr_final", "asr_error", "wake_ack", "voice_token", "voice_busy", "voice_error", "voice_done"]) {
    source.addEventListener(eventName, (event) => {
      try {
        handleAsrEvent(eventName, JSON.parse(event.data));
      } catch (error) {
        handleAsrEvent("asr_error", { message: "语音服务返回了无法解析的内容" });
      }
    });
  }
  source.onerror = () => {
    if (!state.asr.listening) {
      state.asr.ready = false;
      updateVoiceUi();
    }
  };
}

async function toggleVoiceInput() {
  const canStop = state.asr.mode === "manual_input" || state.asr.mode === "capture_command";
  if (canStop) {
    try {
      await fetch("/api/asr/stop", { method: "POST" });
    } catch (error) {
      handleAsrEvent("asr_error", { message: "无法停止语音识别" });
    }
    return;
  }
  if (state.busy || !state.asr.ready) {
    return;
  }
  clearVoiceTranscript();
  try {
    const response = await fetch("/api/asr/start", { method: "POST" });
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      throw new Error(payload.error || "无法启动语音识别");
    }
    state.asr.listening = true;
    updateVoiceUi();
  } catch (error) {
    handleAsrEvent("asr_error", { message: error.message || "无法启动语音识别" });
  }
}

function addErrorMessage(message) {
  const assistant = { role: "assistant", text: message, pending: false };
  state.messages.push(assistant);
  renderMessages();
}

async function sendMessage(event) {
  event.preventDefault();
  if (state.busy || state.voiceBusy) {
    return;
  }

  const prompt = elements.input.value.trim();
  if (!prompt) {
    elements.input.focus();
    return;
  }
  clearVoiceTranscript();

  const userMessage = {
    role: "user",
    text: prompt,
    imageUrl: state.pendingPreviewUrl,
    pending: false,
  };
  const imageFile = state.pendingImage;
  state.pendingPreviewUrl = null;
  state.pendingImage = null;
  elements.imageInput.value = "";
  elements.preview.hidden = true;
  elements.previewImage.removeAttribute("src");
  elements.input.value = "";
  resizeInput();

  state.messages.push(userMessage);
  const assistantMessage = { role: "assistant", text: "", pending: true };
  state.messages.push(assistantMessage);
  renderMessages();

  state.busy = true;
  elements.send.disabled = true;
  setStatus("busy", "正在生成");
  updateVoiceUi();

  const formData = new FormData();
  formData.append("message", prompt);
  if (imageFile) {
    formData.append("image", imageFile, imageFile.name);
  }

  try {
    const response = await fetch("/api/chat", { method: "POST", body: formData });
    if (!response.ok) {
      let message = "请求未能完成";
      try {
        const payload = await response.json();
        message = payload.error || message;
      } catch (error) {
        // Keep the user-facing fallback when the gateway did not return JSON.
      }
      throw new Error(message);
    }

    let streamError = "";
    await consumeSse(response, (eventName, data) => {
      if (eventName === "token") {
        assistantMessage.pending = false;
        assistantMessage.text += data.text || "";
        if (assistantMessage.dom) {
          assistantMessage.dom.text.textContent = assistantMessage.text;
        }
        elements.conversation.scrollTop = elements.conversation.scrollHeight;
      } else if (eventName === "error") {
        streamError = data.message || "模型推理失败";
        assistantMessage.pending = false;
        assistantMessage.text = streamError;
        if (assistantMessage.dom) {
          assistantMessage.dom.text.textContent = streamError;
        }
      } else if (eventName === "done") {
        assistantMessage.pending = false;
      }
    });
    if (streamError) {
      throw new Error(streamError);
    }
  } catch (error) {
    assistantMessage.pending = false;
    assistantMessage.text = error.message || "请求失败，请稍后重试";
    if (assistantMessage.dom) {
      assistantMessage.dom.text.textContent = assistantMessage.text;
    } else {
      renderMessages();
    }
  } finally {
    state.busy = false;
    elements.send.disabled = false;
    updateVoiceUi();
    await refreshHealth();
  }
}

function chooseImage(event) {
  const [file] = event.target.files;
  if (!file) {
    return;
  }
  if (!["image/jpeg", "image/png", "image/webp"].includes(file.type)) {
    clearPendingImage();
    setStatus("error", "图片格式不支持");
    return;
  }
  if (file.size > 10 * 1024 * 1024) {
    clearPendingImage();
    setStatus("error", "图片不能超过 10 MB");
    return;
  }

  if (state.pendingPreviewUrl) {
    URL.revokeObjectURL(state.pendingPreviewUrl);
  }
  state.pendingImage = file;
  state.pendingPreviewUrl = URL.createObjectURL(file);
  elements.previewImage.src = state.pendingPreviewUrl;
  elements.previewName.textContent = file.name;
  elements.preview.hidden = false;
  elements.input.focus();
}

async function startNewChat() {
  if (state.busy || state.voiceBusy) {
    return;
  }
  if (state.asr.mode === "manual_input" || state.asr.mode === "capture_command") {
    await fetch("/api/asr/stop", { method: "POST" }).catch(() => {});
  }
  clearVoiceTranscript();
  clearPendingImage();
  resetLocalConversation();
  await resetRemoteConversation();
  elements.input.focus();
}

elements.form.addEventListener("submit", sendMessage);
elements.imageInput.addEventListener("change", chooseImage);
elements.removeImage.addEventListener("click", clearPendingImage);
elements.newChat.addEventListener("click", startNewChat);
elements.voiceButton.addEventListener("click", toggleVoiceInput);
elements.input.addEventListener("input", resizeInput);
elements.input.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    elements.form.requestSubmit();
  }
});

renderMessages();
resizeInput();
updateVoiceUi();
connectAsrStream();
refreshHealth().then(() => {
  if (state.serviceReady) {
    resetRemoteConversation();
  }
});