"use strict";

const $ = (selector) => document.querySelector(selector);
let siteConfig = { site_title: "BuwuBot", brand_name: "BuwuBot", footer_note: "" };
let siteConfigLoaded = false;
async function loadSiteConfig() {
  if (siteConfigLoaded) return;
  siteConfigLoaded = true;
  try {
    const res = await fetch("/api/site-config");
    if (res.ok) {
      const data = await res.json();
      if (data && typeof data === "object") {
        siteConfig = { ...siteConfig, ...data };
        const footer = $("#footer-note");
        footer.textContent = siteConfig.footer_note || "";
        footer.hidden = !footer.textContent;
        const brand = $("#brand-name");
        if (brand && siteConfig.brand_name) brand.textContent = siteConfig.brand_name;
        if (pages[page]) document.title = pages[page] + " · " + (siteConfig.site_title || "BuwuBot");
      }
    }
  } catch {}
}
const pages = {
  overview: "总览", chat: "本地聊天", memories: "记忆",
  members: "记忆", records: "运行记录", tools: "工具", capabilities: "能力", activities: "活动",
  config: "基础设置", persona: "基础设置", runtime: "基础设置",
  "memory-settings": "记忆设置", retrieval: "记忆设置",
};
const parentPage = {members:"memories", persona:"config", runtime:"config", retrieval:"memory-settings"};
const generalTabs = [["config","模型连接"], ["persona","人格"], ["runtime","运行与作息"]];
const memoryTabs = [["memory-settings","分层策略"], ["retrieval","语义检索"]];
const memoryViews = [["memories","记忆条目"], ["members","成员称呼"]];
function pageTabs(view, tabs) {
  return h("nav", {class:"record-tabs", "aria-label":pages[view]}, tabs.map(([id, title]) =>
    h("a", {href:"#"+id, ...(id === view ? {"aria-current":"page"} : {})}, title)));
}
const labels = {setup:"等待配置", paused:"人工暂停", active:"活跃中", sleeping:"低频查看", night_pause:"夜间暂停", not_started:"尚未启动",
  unchecked:"待检查", available:"可用", unavailable:"等待恢复", needs_attention:"需要检查", disabled:"关闭",
  loading:"正在加载", ready:"已就绪", error:"需要检查", pending:"待处理", running:"处理中", retry_wait:"等待重试",
  succeeded:"已完成", stopped:"已停止", skipped_uncertain:"发送结果不明，已跳过", skipped_recalled:"原消息已撤回", skipped_expired:"任务已过期或取消",
  skipped_ineligible:"已结项，未达到采纳条件", failed_review:"已停止，待排查",
  skipped_duplicate:"同一消息已有回复，已跳过", skipped_merged:"已并入其他批次",
  skipped_silent:"保持沉默",
  core:"核心记忆", feeling:"情绪感受", context:"动态上下文", recent_batches:"最近批次", long_term:"长期记忆", important:"重要长期", secondary:"次要长期", recent:"近期记忆", greeting:"问候", scan:"话题判断", reply:"回复",
  tool:"工具任务", "uncertain fact must remain a candidate":"依据不足，暂存为候选记忆",
  scene:"场景分析", memory:"记忆整理", consolidate:"闲时记忆整理", initiative:"主动私聊", delivery:"回复", image:"图片理解", forward:"转发读取", "forward-images":"转发图片分批读取", config:"配置", decision:"处理判断", sticker:"表情包", qq:"QQ 接入",
  draft:"回复草稿", index:"检索索引", job:"任务调度", memory_recollection:"记忆回忆", persona:"人格管理", runtime:"运行检查", send_uncertain:"发送待核对", skip:"跳过处理"};
Object.assign(labels,{learning:"闲时学习",queued:"待学习",reading:"读取材料",thinking:"整理笔记",held:"手动暂停",abandoned:"已放弃",completed:"已学完",needs_source:"缺少可读资料"});
Object.assign(labels,{planning:"话题判断模型",planning_validation:"话题判断校验",retrieval:"记忆检索模型",
  auxiliary:"辅助模型",vision:"识图模型",chat:"聊天模型",review:"审核模型",expression:"表达审核",
  retrieval_expansion:"检索词扩写",retrieval_ranking:"记忆候选筛选",retrieval_reconstruction:"回忆重建",
  health:"网关健康检查",memory_review:"记忆审核",memory_confidence:"记忆置信度",
  chat_mood:"聊天情绪校验",memory_output_validation:"记忆输出校验",
  memory_content:"记忆候选修正",consolidation_structure:"整理结构校验",
  consolidation_semantic:"整理内容审核",qq_image_download:"QQ 图片下载",dependency_http:"外部服务请求",
  dependency_transport:"连接与传输"});
const detailFieldLabels = {
  fields:"变更项", items:"条目数", count:"数量", persona_id:"目标人格", reason:"说明",
  stage:"阶段", category:"分类", kept:"保留", requeued:"重新排队", state:"状态",
  skipped:"已跳过", updated:"已更新", deleted:"已删除", created:"已新增",
};
const hiddenDetailKeys = new Set([
  "job_id", "qq_message_id", "source_message_id", "asset_hash", "fingerprint",
  "error_type", "origin", "error", "memory_id", "target_id", "source_id", "batch_id",
]);
function formatError(raw) {
  if (!raw) return "—";
  const text = String(raw).trim();
  if (!text) return "—";
  if (labels[text]) return labels[text];
  const parts = text.split(/\s*;\s*/).filter(Boolean).map(part => {
    if (labels[part]) return labels[part];
    if (part === "no independent reviewer configured") return "尚未配置独立复核模型";
    if (part === "gateway response deadline exceeded") return "模型服务响应超时";
    if (part === "gateway transport unavailable") return "模型服务连接中断";
    if (part === "invalid or truncated model response") return "模型返回内容不完整或格式异常";
    if (part === "memory was edited or deleted") return "目标记忆已修改或删除";
    if (part === "re-evaluate the candidate") return "需要重新评估候选";
    if (part === "memory identity cannot be changed by a proposal") return "候选与原记忆的归属冲突";
    const http = part.match(/^gateway HTTP (\d{3})/);
    if (http) {
      const code = Number(http[1]);
      if (code === 401 || code === 403) return "模型服务鉴权失败，请检查密钥";
      if (code === 404) return "模型服务地址或模型名称无效";
      if (code === 408) return "模型服务请求超时";
      if (code === 429) return "模型服务请求过于频繁，等待重试";
      if (code >= 500) return "模型服务暂时不可用，等待恢复";
      return "模型服务返回异常";
    }
    if (/^[A-Za-z0-9_ :;()./-]+$/.test(part) || /\b(?:Error|Exception|Traceback|HTTP)\b/.test(part)) {
      return "服务暂时异常，请稍后重试或查看运行日志";
    }
    return part;
  });
  return [...new Set(parts)].join("；") || "—";
}
function formatEmbeddingError(raw) {
  if (!raw) return "";
  const text = String(raw).trim();
  if (!text) return "";
  if (/embedding HTTP/i.test(text)) return "外部向量服务返回异常，请检查接口配置。";
  if (/dimensions/i.test(text)) return "向量维度与当前索引不一致，请核对配置后重建索引。";
  if (/omitted/i.test(text)) return "外部向量服务返回结果不完整。";
  if (/^[A-Za-z0-9_ :;()./-]+$/.test(text) || /\b(?:Error|Exception|Traceback|HTTP|embedding)\b/i.test(text)) {
    return "向量检索初始化异常，已自动回退为文本检索。";
  }
  return text.endsWith("。") ? text : text + "。";
}
function formatEventDetails(details) {
  if (!details || typeof details !== "object" || Array.isArray(details)) return null;
  const entries = Object.entries(details).filter(([key, value]) => !hiddenDetailKeys.has(key) && value !== null && value !== undefined && value !== "");
  if (!entries.length) return null;
  const lines = entries.map(([key, value]) => {
    const label = detailFieldLabels[key] || (/[A-Za-z_]/.test(key) ? null : key);
    if (!label) return null;
    const text = Array.isArray(value)
      ? visibleChildren(value).map(item => (typeof item === "string" ? (detailFieldLabels[item] || textLabel(item)) : String(item))).join("、")
      : typeof value === "boolean" ? (value ? "是" : "否")
      : typeof value === "string" ? (labels[value] || (/^[a-z0-9_:-]{1,40}$/i.test(value) ? value : formatError(value)))
      : typeof value === "number" ? String(value) : "已记录";
    return h("li", {}, `${label}：${text}`);
  }).filter(Boolean);
  if (!lines.length) return null;
  return h("details", {}, h("summary", {}, "查看详情"), h("ul", {}, lines));
}
let page = "overview", config = null, status = null, offset = 0, recordType = "events", qqTab = "sessions", dirty = false;
const scopes = {memories:"all", stickers:"all", members:"all", records:"all"};
const scopePages = {memories:"memories", stickers:"stickers", "sticker-categories":"stickers", members:"members", messages:"records"};
let activityPlugins = {}, stickerPlugin = null;
let activityNavLoaded = false, coreLoadedAt = 0, navSeq = 0;
let memoryQuery = "", memoryTier = "", showMood = false, stickerCollection = "auto", stickerCategory = "", jobState = "";
const textLabel = (value) => labels[value] || value || "—";
const date = (timestamp) => timestamp ? new Date(timestamp * 1000).toLocaleString("zh-CN", {hour12:false}) : "—";
function conversationChoices(includePublic = false) {
  const cfg = config.settings;
  const groups = [...new Set([cfg.group_id, ...(cfg.group_ids || [])].filter(Boolean))];
  const choices = [["all", "全部会话"]];
  if (page !== "members") choices.push(["web:private:local", "本地聊天"]);
  choices.push(...groups.map(id => ["group:" + id, "群 " + id]));
  if (cfg.owner_private_enabled && cfg.owner_id) choices.push(["private:" + cfg.owner_id, "私聊 " + cfg.owner_id]);
  for (const id of cfg.private_ids || []) if (id !== cfg.owner_id) choices.push(["private:" + id, "私聊 " + id]);
  if (includePublic) choices.push(["knowledge:public", "公开学习知识"]);
  if (!choices.some(([id]) => id === scopes[page])) scopes[page] = "all";
  return choices;
}
function scopeSelect(includePublic = false, onReload = refresh) {
  const choices = conversationChoices(includePublic);
  return h("select", {"aria-label":"切换会话", onChange: event => {
    scopes[page] = event.target.value; offset = 0; run(onReload);
  }}, choices.map(([value, label]) => h("option", {value, selected: value === scopes[page]}, label)));
}
function formatScope(groupId) {
  if (!groupId) return "";
  if (groupId === "web:private:local") return "本地聊天";
  if (groupId === "knowledge:public") return "公开知识";
  if (groupId.startsWith("persona:core:") || groupId.startsWith("core:")) return "角色共用";
  if (groupId.startsWith("private:")) return "私聊 " + groupId.slice(8);
  return "群 " + groupId.replace(/^group:/, "");
}
const tagLabels = {
  "persona_growth:habit": "表达习惯",
  "persona_growth:interest": "角色兴趣",
  "persona_growth:opinion": "角色观点",
  "persona_growth:view": "角色观点",
  "owner_teaching:owner": "主号教导",
};
function formatTag(tag) {
  if (!tag) return "";
  if (tagLabels[tag]) return tagLabels[tag];
  if (tag.startsWith("persona_growth:")) return "角色成长";
  if (tag.startsWith("owner_teaching:")) return "主号教导";
  if (tag.startsWith("teaching:")) return "教导记录";
  if (tag.startsWith("expression:")) return "表达偏好";
  if (/^[a-z0-9_]+:[a-z0-9_:-]+$/i.test(tag)) return "";
  return tag;
}
function statusDot(tone) {
  return h("span", {class:"status-dot" + (tone ? " " + tone : ""), "aria-hidden":"true"});
}

function icon(name) {
  const paths = {
    home:["M3 3h7v8H3zM14 3h7v5h-7zM3 15h7v6H3zM14 12h7v9h-7z"],
    file:["M14 3H5v18h14V8Z","M14 3v5h5M8 12h8M8 16h6"],
    menu:["M3 6h18M3 12h18M3 18h18"], close:["m6 6 12 12M6 18 18 6"],
    sidebar:["M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2Z","M9 4v16"],
    messages:["M16 12a3 3 0 0 1-3 3H8l-5 3V6a3 3 0 0 1 3-3h7a3 3 0 0 1 3 3Z","M20 9q1 1 1 3v9l-4-2h-6"],
    book:["M12 6Q8 3 2 5v14q6-2 10 1 4-3 10-1V5Q16 3 12 6v14"],
    globe:["M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM3 12h18M12 3q-8 9 0 18 8-9 0-18Z"],
    settings:["M3 7h4m6 0h8M3 17h9m6 0h3M13 7a3 3 0 1 1-6 0 3 3 0 0 1 6 0Zm5 10a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z"],
    layers:["m2 7 10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5"],
    arrow:["M4 12h16m-7-7 7 7-7 7"], send:["M12 20V4m-7 7 7-7 7 7"], down:["M12 4v16m-7-7 7 7 7-7"],
    chat:["M21 14a4 4 0 0 1-4 4H9l-6 4V6a4 4 0 0 1 4-4h10a4 4 0 0 1 4 4Z","M8 8h8M8 12h5"],
    memory:["M4 6c0-4 16-4 16 0s-16 4-16 0Z","M4 6v6c0 4 16 4 16 0V6M4 12v6c0 4 16 4 16 0v-6"],
    smile:["M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z","M8 14c2 3 6 3 8 0M8 9h.01M16 9h.01"],
    tool:["m14 7 3 3 4-4a6 6 0 0 1-7 8L6 22l-4-4 8-8a6 6 0 0 1 8-7Z"],
    cube:["m12 2 9 5v10l-9 5-9-5V7Z","m3 7 9 5 9-5M12 12v10M7 4.5l9 5"],
    pulse:["M2 12h5l3-8 4 16 3-8h5"],image:["M3 3h18v18H3Z","m3 17 6-7 6 7 3-4 3 4M15 7h.01"],
    refresh:["M20 8a8 8 0 0 0-14-3L3 8M3 3v5h5M4 16a8 8 0 0 0 14 3l3-3M21 21v-5h-5"],
    connect:["M7 3v5M17 3v5M5 8h14v3a7 7 0 0 1-14 0ZM12 18v4"]
  };
  const svg=document.createElementNS("http://www.w3.org/2000/svg","svg");
  for(const [key,value]of Object.entries({viewBox:"0 0 24 24",width:"24",height:"24",fill:"none",stroke:"currentColor","stroke-width":"1.8","stroke-linecap":"round","stroke-linejoin":"round","aria-hidden":"true"}))svg.setAttribute(key,value);
  for(const d of paths[name] || paths.file){const path=document.createElementNS(svg.namespaceURI,"path");path.setAttribute("d",d);svg.append(path);}
  return svg;
}

// Native append/replaceChildren stringify missing values, including optional hints.
function visibleChildren(children) {
  return children.flat(Infinity).filter(child => child != null && child !== false);
}
function setContent(...children) {
  $("#content").replaceChildren(...visibleChildren(children));
}
function h(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value == null) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2).toLowerCase(), value);
    else if (key === "class") node.className = value;
    else if (key in node && !key.startsWith("aria") && key !== "form") node[key] = value;
    else node.setAttribute(key, value);
  }
  for (const child of visibleChildren(children)) {
    node.append(child instanceof Node ? child : String(child));
  }
  return node;
}
let toastTimer, toastExit;
function notify(message, error = false) {
  message = message || "";
  clearTimeout(toastTimer);
  clearTimeout(toastExit);
  $("#notice").hidden = !error;
  $("#notice").textContent = error ? message : "";
  const toast = $("#toast");
  toast.dataset.state = "open";
  toast.textContent = error ? "" : message;
  if (!error && message) toastTimer = setTimeout(() => {
    toast.dataset.state = "closing";
    toastExit = setTimeout(() => { toast.textContent = ""; }, 160);
  }, 3200);
}
async function api(path, method = "GET", body, {audio = false, signal} = {}) {
  const scopePage = scopePages[path.split(/[?/]/)[0]];
  if (scopePage) {
    path += (path.includes("?") ? "&" : "?") + "conversation_id=" + encodeURIComponent(scopes[scopePage]);
  }
  const response = await fetch("/api/" + path, {method, credentials:"same-origin", signal,
    headers: method === "GET" ? {} : {"Content-Type":"application/json"},
    body: body === undefined ? undefined : JSON.stringify(body)});
  if (response.ok && audio) return response.blob();
  let result;
  try { result = await response.json(); } catch { throw new Error("本机服务返回异常，请查看运行日志。"); }
  if (!response.ok) {
    const error = new Error(typeof result.detail === "string" ? result.detail :
      Array.isArray(result.detail) ? "输入内容不符合要求，请检查填写格式和数值范围。" :
      result.detail?.message || `操作失败（${response.status}），请刷新后重试。`);
    error.detail = result.detail; error.status = response.status; throw error;
  }
  return result;
}
async function run(action, button) {
  if (button) button.disabled = true;
  try { return await action(); }
  catch (error) { notify(error.message || "本机服务连接失败，请确认服务已启动。", true); }
  finally { if (button) button.disabled = false; }
}
const button = (title, action, className = "", pressed) => h("button", {type:"button", class:className,
  ...(pressed === undefined ? {} : {"aria-pressed":String(pressed)}),
  onClick: event => run(action, event.currentTarget)}, title);
const panel = (...children) => h("section", {class:"panel"}, ...children);
const empty = (message) => h("div", {class:"empty"}, h("span", {class:"symbol", "aria-hidden":"true"}, icon("file")), message);
function meterEl(ratio, tone = "") {
  const clamped = Math.max(0, Math.min(1, Number(ratio) || 0));
  const autoTone = tone || (clamped < 0.15 ? "low" : clamped < 0.45 ? "mid" : "");
  return h("progress", {class: "meter" + (autoTone ? " " + autoTone : ""), value: clamped, max: 1});
}
function metricCard(label, ratio, tone = "") {
  const pct = `${(Math.max(0, Math.min(1, Number(ratio) || 0)) * 100).toFixed(1)}%`;
  return h("div", {class:"metric-card"},
    h("div", {class:"metric-card-top"}, h("span", {}, label), h("strong", {}, pct)),
    meterEl(ratio, tone));
}
function metricSummary(label, ratio, pills = []) {
  const pct = `${(Math.max(0, Math.min(1, Number(ratio) || 0)) * 100).toFixed(1)}%`;
  return h("div", {class:"metric-summary"},
    h("div", {class:"metric-bar-group"},
      h("span", {class:"metric-label"}, label),
      meterEl(ratio),
      h("span", {class:"metric-val"}, pct)),
    pills.length ? h("div", {class:"metric-pills"}, pills.map(([k, v]) =>
      h("span", {class:"metric-pill"}, k ? [k, h("strong", {}, v)] : h("strong", {}, v)))) : null);
}
function tagChips(tags) {
  const cleaned = [...new Set((tags || []).map(formatTag).filter(Boolean))];
  if (!cleaned.length) return null;
  return h("div", {class:"tag-list"}, cleaned.map(tag => h("span", {class:"tag"}, tag)));
}
function table(headings, rows, emptyText = "暂无记录", stack = false) {
  return h("div", {class:stack ? "table-wrap stackable" : "table-wrap"}, h("table", {},
    h("thead", {}, h("tr", {}, headings.map(title => h("th", {scope:"col"}, title)))),
    h("tbody", {}, rows.length ? rows.map(cells => h("tr", {}, cells.map((cell, index) =>
      h("td", {}, stack && h("span", {class:"cell-label", "aria-hidden":"true"}, headings[index]), cell)))) :
      h("tr", {}, h("td", {colSpan:headings.length}, empty(emptyText))))));
}
const lastPageOffset = total => Math.max(0, Math.ceil(total / 50) - 1) * 50;
async function fetchPage(resource, filters, nextOffset, seq) {
  const query = new URLSearchParams({...filters, offset:nextOffset, limit:50});
  let data = await api(resource + "?" + query);
  const lastOffset = lastPageOffset(data.total);
  if (seq === navSeq && nextOffset > lastOffset) {
    nextOffset = lastOffset;
    query.set("offset", nextOffset);
    data = await api(resource + "?" + query);
  }
  return {data, nextOffset};
}
function pager(total, currentOffset) {
  const turn = delta => {
    if ($("#content").getAttribute("aria-busy") === "true") return;
    run(() => refresh({viewOnly:true, nextOffset:Math.max(0, currentOffset + delta)}));
  };
  return h("div", {class:"pager"}, h("span", {}, `共 ${total ?? 0} 条`),
    h("button", {type:"button", disabled:currentOffset === 0, onClick:()=>turn(-50)}, "上一页"),
    h("span", {}, `第 ${Math.floor(currentOffset / 50) + 1} 页`),
    h("button", {type:"button", disabled:currentOffset+50>=total, onClick:()=>turn(50)}, "下一页"));
}
async function dismiss(dialog, value = "") {
  if (dialog.dataset.state === "closing") return;
  dialog.dataset.state = "closing";
  if (!reducedMotion.matches) await new Promise(resolve => setTimeout(resolve, 160));
  dialog.close(value);
  delete dialog.dataset.state;
}
function openDialog(dialog) {
  dialog.oncancel = event => {
    event.preventDefault();
    dismiss(dialog);
  };
  dialog.showModal();
}
function confirmDialog(title, message, confirmLabel = "确认") {
  return new Promise(resolve => {
    const cancel = () => dismiss(dialog);
    const dialog = h("dialog", {"aria-label":title, onClose:() => {
      dialog.remove();
      resolve(dialog.returnValue === "confirm");
    }}, h("form", {method:"dialog", onSubmit:event => {
      event.preventDefault();
      dismiss(dialog, "confirm");
    }}, h("div", {class:"dialog-heading"}, h("h2", {}, title),
        h("button", {type:"button", class:"icon-button", "aria-label":"关闭确认窗口", onClick:cancel}, icon("close"))),
      h("p", {}, message),
      h("div", {class:"form-actions"},
        h("button", {type:"button", onClick:cancel}, "取消"),
        h("button", {type:"submit", class:"primary", value:"confirm"}, confirmLabel))));
    document.body.append(dialog);
    openDialog(dialog);
  });
}
async function saveConfig(changes, revision = config.revision, confirmEvictions = false, evictionPreview = null, path = "config") {
  const seq = navSeq;
  if ("owner_id" in changes || "owner_private_enabled" in changes || "private_ids" in changes) {
    const owner = changes.owner_id ?? config.settings.owner_id;
    const ids = changes.private_ids ?? config.settings.private_ids ?? [];
    if (ids.includes(owner)) changes = {...changes, private_ids:ids.filter(id => id !== owner)};
  }
  const saved = await patchSettings(path, {revision, changes, confirm_evictions:confirmEvictions, eviction_preview:evictionPreview});
  if (seq !== navSeq) return;
  config = saved;
  return config;
}

async function patchSettings(path, body) {
  try {
    return await api(path, "PATCH", body);
  } catch (error) {
    const detail = error.detail;
    if (!detail?.eviction_count || body.confirm_evictions || !await confirmDialog("确认淘汰旧表情包",
      `此修改将删除 ${detail.eviction_count} 张自动收集的表情包，确定保存？`, "确认保存")) throw error;
    return api(path, "PATCH", {...body, confirm_evictions:true, eviction_preview:detail.eviction_preview});
  }
}

function channelNotice(plugin) {
  if (status.preview_mode || plugin.active === false) return document.createDocumentFragment();
  if (!status.qq_connected && config.settings.qq_enabled) return h("div",{class:"connection-notice"},h("strong",{},"QQ 未连接"),"请检查接入程序的登录状态和连接设置。");
  return document.createDocumentFragment();
}
function pluginStatus(item) {
  if (item.error || item.blocked_by?.length || (!item.enabled && item.can_enable === false)) return "受阻";
  return item.enabled ? (item.active ? "运行中" : "已启用") : "已停用";
}
function pluginGuards(item) {
  const reasons = {missing:"未安装", incompatible:"版本不兼容", disabled:"已停用",
    broken:"载入异常", blocked:"依赖未就绪", cycle:"循环依赖"};
  const blocked = (item.blocked_by || []).map(b => [b.key, reasons[b.reason] || b.reason || "未就绪"].filter(Boolean).join(" · "));
  const dependents = item.enabled_dependents || [];
  const required = item.required_by || [];
  const toggle = item.enabled
    ? item.can_disable === false && ("请先停用 " + (dependents.join("、") || "依赖此插件的扩展"))
    : item.can_enable === false && ("无法启用 · " + (blocked.join("，") || "请检查插件依赖"));
  const remove = item.can_uninstall === false && ("请先卸载 " + (required.join("、") || "依赖此插件的扩展"));
  return {blocked, toggle:toggle || "", remove:remove || ""};
}
function pluginBadge(item) {
  const label = pluginStatus(item);
  const tone = {"运行中":"ok", "已启用":"ok", "受阻":"warn"}[label] || "";
  return h("span", {class:"badge"}, statusDot(tone), label);
}
const capabilityNames = {
  "audio.synthesize":"语音合成", "audio.transcribe":"语音识别",
  "vision.understand":"视觉理解", "reply.stickers":"表情包库",
};
async function openCapability(cap) {
  const editor = $("#editor");
  if (editor.open) await dismiss(editor);
  if (location.hash !== "#capabilities") history.pushState(null, "", "#capabilities");
  await navigate(cap);
}
function capabilityHints(item, targets = new Map()) {
  const extra = [];
  for (const cap of item.optional_capabilities || []) {
    // Message delivery and learning sources come from activities and tools.
    if (["message.private.send", "message.forward.read", "learning.read", "learning.discover"].includes(cap.name)) continue;
    const target = cap.version === 1 && targets.get(cap.name);
    const label = Object.hasOwn(capabilityNames, cap.name) ? capabilityNames[cap.name] : cap.name;
    const name = cap.version === 1 ? label : label + " v" + cap.version;
    const fallback = target?.fallback ? "，" + target.fallback : "";
    const purpose = isStickerProvider(item) && cap.name === "vision.understand" ? "自动识图入库" : "";
    const message = cap.available ? `已连接${name}能力` + (purpose ? "，可" + purpose : "")
      : `${purpose}需安装并启用「${name}」能力插件（当前未就绪${fallback}）`;
    const jump = cap.available ? null : button("前往能力插件", () => openCapability(cap));
    if (jump) jump.setAttribute("aria-label", "前往能力插件，查看" + name);
    const hint = h("div", {class:"capability-hint full"},
      h("small", {class:cap.available ? "" : "warning"}, statusDot(cap.available ? "ok" : "warn"), message),
      jump);
    if (target) {
      target.row.append(hint);
      targets.delete(cap.name);
    } else extra.push(hint);
  }
  // Older packages may have the setting but no dependency status.
  for (const [name, {row}] of targets) {
    row.append(h("small", {}, `需启用「${capabilityNames[name]}」能力插件。`));
  }
  return extra;
}
async function refreshPluginList() {
  // An installation may finish after the user has started editing another view.
  if (Object.hasOwn(pluginPages, page)) await refresh();
  else await loadActivityNavigation(true);
}
const pluginPages = {tools:"tool", capabilities:"capability", activities:"activity"};
const pluginTypes = {
  tool: {label:"工具", icon:"tool"},
  capability: {label:"能力", icon:"layers"},
  activity: {label:"活动", icon:"connect"},
};
function pluginType(item) {
  const type = item.plugin_type || item.category || item.kind;
  return type === "skill" ? "tool" : type;
}
function pluginCard(item) {
  const type = pluginType(item);
  const {label, icon: symbol} = pluginTypes[type];
  const activity = type === "activity";
  const name = item.name || item.id;
  const path = (activity ? "activity" : "skill") + "-plugins/" + encodeURIComponent(item.id);
  const guard = pluginGuards(item);
  const toggle = button(item.enabled ? "停用" : "启用", async () => {
    await api(path + "/enabled", "PATCH", {revision:item.revision, enabled:!item.enabled});
    await refreshPluginList();
    notify(item.enabled ? "插件已停用" : "插件已启用");
  });
  const remove = button("卸载", async () => {
    const note = activity ? "活动将停止，历史记录和记忆会保留。" : "";
    if (!await confirmDialog("卸载插件", "确定卸载「" + name + "」？" + note, "卸载")) return;
    await api(path + "?revision=" + item.revision, "DELETE", {});
    await refreshPluginList();
    notify("插件已卸载");
  }, "danger");
  for (const [control, reason] of [[toggle, guard.toggle], [remove, guard.remove]]) {
    control.disabled = Boolean(reason);
    control.title = reason;
  }
  const settings = !activity && !isStickerProvider(item) && item.settings?.length
    ? button("设置", () => skillSettingsEditor(item)) : null;
  const learningSource = type === "tool" && item.provides?.some(
    cap => cap.name === "learning.read" || cap.name === "learning.discover");
  return h("article", {class:"panel plugin"},
    h("div", {class:"panel-heading"}, h("h3", {}, name), pluginBadge(item)),
    h("div", {class:"plugin-meta"},
      h("span", {class:"badge plugin-type", "data-plugin-type":type}, icon(symbol), label),
      learningSource && h("span", {class:"badge plugin-source", title:"可作为自主学习来源", "aria-label":"可作为自主学习来源"}, icon("book")),
      h("small", {}, [item.key, item.version && "v" + item.version, item.commands?.length ? "直通指令" : ""].filter(Boolean).join(" · "))),
    item.description && h("p", {}, item.description),
    !guard.toggle && guard.blocked.length > 0 && h("p", {class:"warning"}, guard.blocked.join("，")),
    [item.error, guard.toggle, guard.remove].filter(Boolean).map(message => h("p", {class:"warning"}, message)),
    h("div", {class:"item-actions"}, toggle, settings, remove));
}

async function renderPlugins(seq, capabilityTarget) {
  const type = pluginPages[page];
  const activity = type === "activity";
  const resource = activity ? "activity-plugins" : "skill-plugins";
  const data = await api(resource);
  if (seq !== navSeq) return;
  const items = data.items.filter(item => item.installed && pluginType(item) === type);
  const filename = h("span", {class:"hint", role:"status"}, "ZIP · 最大 8 MiB");
  const file = h("input", {type:"file", name:"package", accept:".zip,application/zip", hidden:true,
    onChange:() => { filename.textContent = file.files[0]?.name || "ZIP · 最大 8 MiB"; }});
  const upload = h("form", {class:"panel install", onSubmit:event => {
    event.preventDefault();
    run(async () => {
      const selected = file.files[0];
      if (!selected) throw new Error("请先选择插件包。");
      if (selected.size > 8 * 1024 * 1024) throw new Error("插件包不能超过 8 MiB。");
      const response = await fetch("/api/" + resource + "/install", {method:"POST", credentials:"same-origin",
        headers:{"Content-Type":"application/zip"}, body:selected});
      const result = await response.json();
      if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : result.detail?.message || "请检查插件包。");
      const destination = Object.keys(pluginPages).find(key => pluginPages[key] === pluginType(result));
      if (seq === navSeq && destination && destination !== page) {
        await loadActivityNavigation(true, seq);
        if (seq === navSeq) location.hash = "#" + destination;
      } else await refreshPluginList();
      notify(result.enabled ? "插件已安装并恢复启用。" : "插件已安装。");
    }, event.submitter);
  }}, file, h("div", {class:"package-info"}, h("h2", {}, "本地插件包"), filename),
    h("div", {class:"header-actions"},
      h("button", {type:"button", onClick:() => file.click()}, "选择文件"),
      h("button", {type:"submit", class:"primary"}, "安装")));
  const cards = items.map(pluginCard);
  setContent(upload, items.length ? h("div", {class:"plugin-list"}, cards)
    : empty("暂无" + pluginTypes[type].label + "插件"));
  if (type === "capability" && capabilityTarget) {
    const index = items.findIndex(item => item.provides?.some(cap =>
      cap.name === capabilityTarget.name && cap.version === capabilityTarget.version));
    const target = cards[index] || upload;
    target.tabIndex = -1;
    target.focus({preventScroll:true});
    target.scrollIntoView({block:"center"});
  }
}
// Plugin manifests have a fixed schema. Keep UI-only examples and units here.
// Older installed packages may still include full instructions in their labels.
const pluginFieldHelp = {
  vision: {
    vision_model: {label:"视觉模型", placeholder:"留空用辅助模型，其次用主模型"},
    vision_base_url: {label:"接口地址", placeholder:"留空复用主模型网关"},
    vision_api_key: {label:"接口密钥", placeholder:"留空复用主模型密钥",
      hint:"未设专用密钥时，主模型密钥会发往此网关。"},
  },
  asr: {
    asr_python: {label:"解释器路径", placeholder:"语音环境的 Python 路径"},
    asr_model_dir: {label:"语音模型目录", placeholder:"包含 model.bin 的目录"},
  },
  voice_tts: {
    tts_mode: {label:"引擎模式", options:[
      ["openai","OpenAI 兼容"], ["fish","Fish Audio / Fish-Speech"], ["gpt_sovits","GPT-SoVITS"],
      ["indextts2","IndexTTS2 · 情绪联动"]]},
    tts_base_url: {label:"接口地址", placeholder:"服务前缀或完整接口地址",
      hint:"支持本地 HTTP 或云端 HTTPS。仅填写可信地址。"},
    tts_api_key: {label:"接口密钥", placeholder:"免鉴权服务可留空",
      hint:"密钥会发往所填地址，切换服务时请核对或清除。"},
    tts_model: {label:"语音模型", placeholder:"OpenAI 兼容服务或 IndexTTS2 的模型名"},
    tts_voice: {label:"音色标识", placeholder:"音色名、参考 ID 或参考音频路径"},
    tts_prompt_text: {label:"参考文本", placeholder:"GPT-SoVITS 参考音频的原文"},
    tts_speed: {label:"语速倍率", placeholder:"0.5–2.0", hint:"默认 1.0，Fish 使用服务端语速。"},
    tts_format: {label:"音频格式", options:[["mp3","MP3"], ["wav","WAV"], ["ogg","OGG"]],
      hint:"选择引擎支持的格式，GPT-SoVITS 建议使用 WAV。"},
  },
  bilibili_video: {
    allow_frames: {label:"画面识别", capability:"vision.understand"},
    allow_audio: {label:"语音转写", capability:"audio.transcribe"},
  },
  dice: {
    default_sides: {label:"默认骰面", placeholder:"如 100 或 20"},
    max_dice_count: {label:"单次骰数上限", placeholder:"1–500"},
    max_dice_sides: {label:"骰面上限", placeholder:"2–100000"},
    max_rounds: {label:"轮数上限", placeholder:"1–20"},
  },
  media_gen: {
    api_base_url: {label:"接口地址", placeholder:"https://api.example.com/v1"},
    api_key: {label:"接口密钥"},
    image_endpoint: {label:"生图路径", placeholder:"/images/generations 或 /chat/completions"},
    video_endpoint: {label:"视频路径", placeholder:"/chat/completions"},
    max_concurrency: {label:"最大并发", placeholder:"1–10", hint:"图片和视频共用，设为 1 时依次生成。"},
    image_timeout: {label:"生图超时", placeholder:"15–300", unit:"秒"},
    video_timeout: {label:"视频超时", placeholder:"30–600", unit:"秒"},
  },
  web_search: {
    max_results: {label:"结果上限", placeholder:"1–10"},
    max_chars: {label:"正文字数上限", placeholder:"1000–12000"},
  },
};
function skillSettingsFields(item) {
  const configured = new Set(item.secret_fields_set);
  const limits = isStickerProvider(item) ? {sticker_total:10000, sticker_per_category:2000} : null;
  const legacyVideo = item.id === "bilibili_video" && item.settings.some(field => field.name === "asr_python");
  const fields = legacyVideo ? {...pluginFieldHelp.asr, allow_frames:pluginFieldHelp.bilibili_video.allow_frames}
    : pluginFieldHelp[item.id];
  const rows = item.settings.map(setting => {
    const {name, label, secret, type} = setting;
    const help = fields?.[name] || {};
    const title = label && label.length <= 6 ? label : help.label || label;
    if (help.options && !secret) {
      const current = item.config[name] ?? setting.default;
      const select = h("select", {name}, help.options.map(([key, text]) =>
        h("option", {value:key, selected:key === current}, text)));
      return labeledField(title, select, help);
    }
    const saved = secret && configured.has(name);
    const input = h("input", {name, type:secret ? "password" : type === "boolean" ? "checkbox" : type === "integer" ? "number" : "text",
      ...(limits?.[name] ? {min:1, max:limits[name]} : {}),
      ...(type === "boolean" ? {checked:item.config[name] ?? setting.default} :
        {value:secret ? "" : item.config[name] ?? setting.default}),
      ...(type === "integer" ? {step:1, required:true} : {}),
      placeholder:saved ? "已保存，留空保留" : help.placeholder || (secret ? "尚未设置" : ""),
      autocomplete:secret ? "new-password" : "off"});
    if (item.id === "voice_tts" && name === "tts_speed") {
      Object.assign(input, {type:"number", min:0.5, max:2, step:"any", required:true});
    }
    const row = labeledField(title, input, help);
    if (saved) row.append(h("label", {}, h("input", {type:"checkbox", name:"__clear_" + name}), "清除此凭证"));
    return row;
  });
  const targets = new Map();
  item.settings.forEach(({name}, i) => {
    const capability = fields?.[name]?.capability;
    if (capability) targets.set(capability, {row:rows[i]});
  });
  return rows.concat(capabilityHints(item, targets));
}
function saveSkillSettings(item, changes) {
  return patchSettings(`skill-plugins/${encodeURIComponent(item.id)}/settings`, {revision:item.revision, changes});
}
function voicePreview() {
  const controller = new AbortController();
  const status = h("small", {role:"status"}, "使用已保存的设置，最多 200 字。");
  const input = h("input", {type:"text", maxLength:200, value:"你好呀，语音试听正常。",
    "aria-label":"试听短句", placeholder:"输入试听短句", onKeydown:event => {
      if (event.key === "Enter" && !event.isComposing) {
        event.preventDefault();
        preview.click();
      }
    }});
  const player = h("audio", {controls:true, hidden:true, "aria-label":"试听音频"});
  let url;
  function clearAudio() {
    if (!url) return;
    player.pause();
    player.hidden = true;
    player.removeAttribute("src");
    player.load();
    URL.revokeObjectURL(url);
    url = null;
  }
  $("#editor").addEventListener("close", () => {
    controller.abort();
    clearAudio();
  }, {once:true});
  const preview = button("试听", async () => {
    clearAudio();
    unload.disabled = true;
    status.className = "";
    status.textContent = "正在合成…";
    try {
      const text = input.value.trim();
      const blob = await api("voice/preview", "POST", text ? {text} : {},
        {audio:true, signal:controller.signal});
      if (controller.signal.aborted) return;
      url = URL.createObjectURL(blob);
      player.src = url;
      player.hidden = false;
      status.textContent = "使用已保存的设置。";
      try { await player.play(); }
      catch (error) {
        if (controller.signal.aborted) return;
        if (error.name === "NotAllowedError") status.textContent = "请点击播放器开始试听。";
        else {
          status.className = "warning";
          status.textContent = "无法播放，请检查音频格式。";
        }
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      status.className = "warning";
      status.textContent = error.status ? error.message : "试听失败，请检查本机服务后重试。";
    } finally {
      unload.disabled = false;
    }
  });
  const unload = button("释放显存", async () => {
    preview.disabled = true;
    status.className = "";
    status.textContent = "正在请求本机语音服务释放显存…";
    try {
      const result = await api("voice/unload", "POST", {}, {signal:controller.signal});
      status.textContent = result.message;
    } catch (error) {
      if (controller.signal.aborted) return;
      status.className = "warning";
      status.textContent = error.status ? error.message : "释放显存失败，请检查本机语音服务。";
    } finally {
      preview.disabled = false;
    }
  });
  unload.title = "仅向已保存的本机语音服务请求释放显存";
  return h("section", {class:"field voice-preview", "aria-label":"语音试听"},
    input, h("div", {class:"field-value"}, preview, unload), status, player);
}
function skillSettingsEditor(item) {
  const fields = skillSettingsFields(item);
  if (item.id === "voice_tts" && pluginType(item) === "capability" && item.enabled && item.active !== false) {
    fields.push(voicePreview());
  }
  showEditor(item.name+"设置",fields,form=>{
    const changes={};
    for(const setting of item.settings) {
      const value=form.get(setting.name);
      if(setting.secret) {
        if(form.has("__clear_"+setting.name))changes[setting.name]="";
        else if(value)changes[setting.name]=String(value);
      } else changes[setting.name]=setting.type==="boolean"?form.has(setting.name):setting.type==="integer"?Number(value):String(value??"");
    }
    return saveSkillSettings(item, changes);
  });
}
function saveActivityConfig(plugin, changes, revision=config.revision) {
  return saveConfig(changes,revision,false,null,`plugins/${encodeURIComponent(plugin.id)}/settings`);
}
function setHeaderActions(...nodes) {
  $("#header-extra")?.replaceChildren(...nodes.filter(Boolean));
}
function saveButton() {
  return h("button", {type:"submit", form:"page-form", class:"primary"}, "保存");
}
function activitySettingsForm(plugin) {
  if (!plugin.settings_sections?.length) return empty("此插件没有可修改的设置。");
  setHeaderActions(saveButton());
  const initial = plugin.enabled_setting ? {[plugin.enabled_setting]:plugin.enabled} : {};
  const form=configForm((changes,revision)=>saveActivityConfig(plugin,changes,revision), initial);
  const targets = new Map();
  for (const section of plugin.settings_sections) {
    const rows = section.fields.map(item => {
      const row = field(item.key, item.label, item.type, item);
      if (item.capability) targets.set(item.capability, {row, fallback:item.fallback});
      return row;
    });
    form.append(configSection(section.title, section.description, rows));
  }
  form.append(...capabilityHints(plugin, targets));
  const toggle = form.elements[plugin.enabled_setting];
  if (toggle) {
    const reason = pluginGuards(plugin).toggle;
    toggle.checked = plugin.enabled;
    toggle.disabled = Boolean(reason);
    if (reason) toggle.closest(".field").append(h("small", {class:"warning"}, reason));
  }
  return form;
}
async function loadActivity() {
  const plugin=activityPlugins[page];
  if(!plugin) {setContent(empty("活动未安装或已移除。"));return;}
  if((plugin.channel_id || plugin.id)==="qq")return loadChannels(plugin);
  setContent(
    h("div", {class:"channel-summary"}, pluginBadge(plugin),
      h("span", {class:"hint"}, plugin.status_message || (plugin.connected ? "已连接" : "未连接"))),
    activitySettingsForm(plugin));
}
function isStickerProvider(item) {
  return pluginType(item) === "capability" && !item.entrypoint &&
    item.provides?.some(cap => cap.name === "reply.stickers" && cap.version === 1);
}
async function loadActivityNavigation(force = false, seq = navSeq) {
  if (!force && activityNavLoaded) return;
  const data=await api("plugins");
  if (seq !== navSeq) return;
  const link = (key, name, symbol) => {
    pages[key] = name;
    return h("a", {href:"#"+key, "data-page":key, title:name, "aria-label":name,
      ...(page === key ? {"aria-current":"page"} : {})}, symbol, h("span", {}, name));
  };
  delete pages.stickers;
  for (const key of Object.keys(activityPlugins)) delete pages[key];
  const providers = data.items.filter(item => item.installed && isStickerProvider(item));
  stickerPlugin = providers.find(item => item.active) || providers.find(item => item.settings?.length);
  const items = data.items.filter(item => pluginType(item) === "activity" && item.installed);
  activityPlugins = Object.fromEntries(items.map(item => ["activity-" + item.page_id, item]));
  const links = items.map(item => link("activity-" + item.page_id, item.name || item.page_id, activityIcon(item)));
  if (stickerPlugin?.active) links.unshift(link("stickers", "表情包", icon("image")));
  else if (stickerPlugin) pages.stickers = "表情包";
  $("#feature-nav").replaceChildren(...links);
  $("#feature-group").hidden = !links.length;
  activityNavLoaded = true;
}
function activityIcon(item) {
  const id = item.channel_id || item.page_id || item.id;
  return icon(id === "qq" ? "messages" : id === "learning" ? "book" : "globe");
}
async function loadChannels(plugin) {
  const cfg=config.settings;
  const form=qqTab === "settings" ? activitySettingsForm(plugin) : null;
  const save=changes=>saveActivityConfig(plugin,changes);
  const groups=[...new Set([cfg.group_id,...cfg.group_ids].filter(Boolean))];
  const rows=groups.map(id=>["QQ 群聊",h("strong",{},id),h("span",{class:"badge"},"已授权"),
    button("移除",async()=>{
      if(dirty)throw new Error("请先保存 QQ 设置，再修改会话授权。");
      if(!await confirmDialog("移除群聊授权", `移除群 ${id} 的授权？已保存的记忆仍会保留。`, "确认移除"))return;
      const remaining=groups.filter(x=>x!==id);
      await save({group_id:remaining[0]||"",group_ids:remaining.slice(1)});await refresh();notify("已移除群聊授权。");
    },"danger")]);
  if(cfg.owner_id) rows.push(["QQ 私聊",h("span",{class:"inline-id"},h("strong",{},cfg.owner_id),h("span",{class:"badge"},"主人")),h("span",{class:cfg.owner_private_enabled?"badge":"muted"},cfg.owner_private_enabled?"已授权":"未授权"),
    button(cfg.owner_private_enabled?"关闭":"允许",async()=>{if(dirty)throw new Error("请先保存 QQ 设置，再修改会话授权。");await save({owner_private_enabled:!cfg.owner_private_enabled});await refresh();})]);
  for(const id of (cfg.private_ids || []).filter(x=>x!==cfg.owner_id)) rows.push(["QQ 私聊",id,h("span",{class:"badge"},"已授权"),button("移除",async()=>{
    if(dirty)throw new Error("请先保存 QQ 设置，再修改会话授权。");
    if(!await confirmDialog("移除私聊授权", `移除与 ${id} 私聊的授权？`, "确认移除"))return;
    await save({private_ids:cfg.private_ids.filter(x=>x!==id)});await refresh();notify("已移除私聊授权。");
  },"danger")]);
  const target=h("input",{name:"target",inputMode:"numeric",pattern:"[0-9]{1,20}",maxLength:20,required:true,autocomplete:"off"});
  const targetLabel=h("span",{},"群号");
  const type=h("select",{name:"kind",onChange:()=>{targetLabel.textContent=type.value==="group"?"群号":"QQ 号";}},
    h("option",{value:"group"},"群聊"),h("option",{value:"private"},"私聊"));
  const add=h("form",{class:"channel-add",onSubmit:event=>{
    event.preventDefault();run(async()=>{
      if(dirty)throw new Error("请先保存 QQ 设置，再修改会话授权。");
      const id=target.value.trim();
      if(!/^[0-9]{1,20}$/.test(id))throw new Error("请填写有效的数字号码。");
      let changes;
      if(type.value==="group") {
        if(groups.includes(id))throw new Error("该群已在授权列表中。");
        changes=cfg.group_id?{group_ids:[...cfg.group_ids,id]}:{group_id:id};
      } else {
        if(id===cfg.self_id)throw new Error("不能将机器人自己添加为私聊对象。");
        if(id===cfg.owner_id)changes={owner_private_enabled:true};
        else {if(cfg.private_ids.includes(id))throw new Error("该对象已在授权列表中。");changes={private_ids:[...cfg.private_ids,id]};}
      }
      await save(changes);await refresh();notify("会话授权已添加。");
    },event.submitter);
  }},h("label",{class:"field"},"类型",type),h("label",{class:"field"},targetLabel,target),h("button",{type:"submit",class:"primary"},"新增"));
  const tabs = h("div", {class:"record-tabs"}, [["sessions", "会话授权"], ["settings", "连接与回复"]].map(([key, title]) =>
    button(title, async () => {
      if (qqTab === key) return;
      const seq = navSeq;
      if (dirty && !await confirmDialog("放弃未保存的修改", "设置尚未保存，切换将放弃修改。是否继续？", "确认切换")) return;
      if (seq !== navSeq) return;
      dirty = false; qqTab = key; await refresh({viewOnly:true});
    }, qqTab === key ? "active" : "", qqTab === key)));
  const summary = h("section", {class:"channel-summary"},
    h("div", {class:"channel-identity"}, activityIcon(plugin), h("strong", {}, "QQ 聊天"),
      pluginBadge(plugin),
      h("span", {}, status.qq_mode === "night_pause" ? "夜间暂停" : status.qq_connected ? "已连接" : "未连接")),
    tabs);
  const body = qqTab === "settings"
    ? [form]
    : [
        !plugin.enabled ? h("p", {class:"connection-notice"}, "QQ 聊天已停用，重新启用后授权生效。") : document.createDocumentFragment(),
        add,
        table(["类型","会话","状态","操作"], rows, "尚未授权任何会话"),
      ];
  setContent(channelNotice(plugin), summary, ...body);
}

// Decorative contour lines, independent of runtime measurements.
function contourArt() {
  const ns = "http://www.w3.org/2000/svg";
  const art = document.createElementNS(ns, "svg");
  art.setAttribute("viewBox", "0 0 480 240");
  art.setAttribute("aria-hidden", "true");
  art.setAttribute("class", "contours");
  for (let i = 0; i < 34; i++) {
    const line = document.createElementNS(ns, "path");
    const y = 42 + i * 5;
    line.setAttribute("d", `M-12 ${y} C96 ${y+16} 102 ${250-i*4} 214 ${155-i*2}
      S334 ${-68+i*10} 500 ${118+i*3}`);
    line.setAttribute("opacity", String(0.18 + 0.55 * Math.sin(Math.PI * i / 34)));
    art.append(line);
  }
  return art;
}
function updateStatus(snapshot) {
  const mode = snapshot.mode || "setup";
  const tone = mode === "active" ? "ok" : mode === "setup" ? "warn" : "";
  const label = {active:"运行中", paused:"已暂停", setup:"待配置", sleeping:"低频运行"}[mode] || textLabel(mode);
  $("#live-status").replaceChildren(statusDot(tone), label);
}
async function loadOverview(seq) {
  const cfg = config.settings;
  const jobs = await api("jobs?limit=6&pending_only=true");
  if (seq !== navSeq) return;
  const ready = status.configured;
  const modelTone = {available:"ok", unavailable:"err", needs_attention:"err"}[status.model_state] || "warn";
  const hero = h("section", {class:"hero"}, contourArt(),
    h("div", {class:"hero-copy"}, h("small", {}, "当前人格"),
      h("h2", {}, cfg.persona_name || "本地助手"),
      h("p", {class:"model-line"}, statusDot(modelTone), cfg.primary_model || "模型服务", " · ",
        textLabel(status.model_state || "unchecked")),
      !ready ? h("p", {class:"hint"}, "设置人格和模型，启用运行后即可对话。") : null,
      h("div", {class:"item-actions"},
        h("a", {class:"action primary", href:ready ? "#chat" : "#config"},
          ready ? "开始聊天" : "前往设置", icon("arrow")),
        h("a", {class:"action", href:ready ? "#persona" : "#chat"}, ready ? "编辑人格" : "本地聊天"))));
  const detail = (name, title, href, rows) => panel(
    h("div", {class:"panel-heading"}, h("h2", {}, icon(name), title),
      h("a", {href, "aria-label":title + "设置"}, "设置", icon("arrow"))),
    h("dl", {class:"readings"}, rows.map(([label,value]) =>
      h("div", {}, h("dt", {}, label), h("dd", {}, value)))));
  const seconds = value => value == null ? "—" : value + " 秒";
  const heartbeat = detail("pulse", "运行心跳", "#runtime", [
    ["最近心跳", status.last_heartbeat ? new Date(status.last_heartbeat * 1000).toLocaleTimeString("zh-CN", {hour12:false}) : "等待中"],
    ["活跃间隔", seconds(cfg.active_poll_seconds)], ["空闲间隔", seconds(cfg.sleeping_poll_seconds)]]);
  const retrieval = detail("layers", "记忆检索", "#retrieval", [
    ["检索策略", "本地关键词与规则"],
    ["向量来源", {local:"本地模型", api:"外部服务"}[cfg.embedding_provider] || "未启用"],
    ["索引状态", status.embedding?.error ? formatEmbeddingError(status.embedding.error) :
      cfg.embedding_provider === "none" ? "已关闭" : textLabel(status.embedding?.state)]]);
  const pending = jobs.items.filter(item=>["pending","running","retry_wait","needs_attention"].includes(item.state));
  const tasks = h("section", {class:"panel pending-tasks"}, h("div", {class:"panel-heading"},
    h("h2", {}, icon("file"), "待处理任务", h("span", {class:"badge"}, status.pending_jobs ?? pending.length)),
    h("a", {href:"#records", onClick:() => { recordType = "jobs"; jobState = ""; }}, "查看全部", icon("arrow"))),
    pending.length ? table(["类型", "状态", "时间"], pending.map(job=>[textLabel(job.kind),textLabel(job.state),date(job.created_at)]))
      : empty("暂无待处理任务"));
  setContent(hero, h("div", {class:"overview-grid"}, heartbeat, retrieval), tasks);
}

const integerBounds = {
  owner_initiative_interval_minutes:[15,1440], owner_initiative_unanswered_hours:[24,720],
  active_poll_seconds:[5,3600], inactive_after_seconds:[30,86400], sleeping_poll_seconds:[30,86400],
  qq_ambient_reply_delay_seconds:[0,300], history_reply_hours:[1,168], retention_days:[1,365],
  embedding_dimensions:[1,16384], local_threads:[1,4], local_batch_size:[1,32],
  background_concurrency:[1,4], model_timeout_seconds:[5,600],
};
function labeledField(title, input, {hint, unit, full} = {}) {
  if (input.type === "number" && !input.placeholder && input.min != null && input.max != null &&
      input.min !== "" && input.max !== "") input.placeholder = `${input.min}–${input.max}`;
  const control = unit ? h("span", {class:"field-value"}, input, h("small", {}, unit)) : input;
  return h("div", {class:"field" + (full ? " full" : "")},
    input.type === "checkbox" ? h("label", {class:"check-field"}, input, title)
      : h("label", {class:"field-label"}, title, control),
    hint && h("small", {}, hint));
}
function numberField(title, attrs, unit, hint) {
  return labeledField(title, h("input", {type:"number", ...attrs}), {unit, hint});
}
const timeUnits = {seconds:"秒", minutes:"分钟", hours:"小时", days:"天"};
function field(name, title, type = "text", {hint, options, bounds = integerBounds[name], placeholder = ""} = {}) {
  const value = config.settings[name];
  let input;
  if (options) input = h("select", {name}, options.map(([key,label]) =>
    h("option", {value:key, selected:String(value) === key}, label)));
  else if (type === "textarea") input = h("textarea", {name, placeholder,
    value:Array.isArray(value) ? value.join("\n") : value || "", rows:name === "persona" ? 18 : 3});
  else if (type === "checkbox") input = h("input", {name, type, checked:value, "aria-label":title});
  else if (type === "password") input = h("input", {name, type, value:"", autocomplete:"new-password",
    placeholder:config.settings[name+"_set"] ? "已保存，留空保留" : "尚未设置"});
  else input = h("input", {name, type, placeholder, autocomplete:"off",
    value:name === "aliases" ? (value || []).join("，") : value ?? ""});
  if (name === "mood_half_life_minutes") Object.assign(input, {min:1,max:10080,step:"any"});
  if (type === "number" && bounds) {
    const [min,max] = bounds;
    input.min = min;
    if (max != null) input.max = max;
    input.step = 1;
    input.required = true;
  }
  if (name === "group_id" || name === "self_id") { input.inputMode = "numeric"; input.pattern = "[0-9]*"; }
  const unit = type === "number" ? timeUnits[name.split("_").at(-1)] : null;
  return labeledField(title, input, {hint, unit, full:type === "textarea"});
}
function configSection(title, description, fields, badgeText = "") {
  return h("section", {class:"panel form-section"},
    h("div", {class:"panel-heading"}, h("h2", {}, title), badgeText ? h("span", {class:"badge"}, badgeText) : null),
    description ? h("p", {class:"hint"}, description) : null, h("div", {class:"form-grid"}, fields));
}
function configForm(saver=saveConfig, overrides={}, successMessage="配置已保存。") {
  const initial = structuredClone(config);
  Object.assign(initial.settings, overrides);
  const form = h("form", {id:"page-form", onInput:()=>{dirty=true;}, onSubmit:event=>{
    event.preventDefault(); return run(async()=>{
      const changes = {};
      for (const input of form.elements) {
        if (!input.name || input.disabled) continue;
        let value = input.type === "checkbox" ? input.checked :
          input.type === "number" ? Number(input.value) : input.value;
        if (input.type === "password" && value === "") continue;
        if (Array.isArray(initial.settings[input.name])) {
          value = value.split(input.name === "aliases" ? /[,，\n]/ : /\n/).map(x=>x.trim()).filter(Boolean);
        }
        if (JSON.stringify(value) !== JSON.stringify(initial.settings[input.name])) changes[input.name] = value;
      }
      if (!Object.keys(changes).length) { notify("没有需要保存的修改。"); dirty=false; return; }
      await saver(changes, initial.revision);
      if (!form.isConnected) return;
      dirty=false; await refresh(); notify(status.preview_mode ? "预览配置已保存。" : successMessage);
    }, event.submitter);
  }});
  return form;
}
async function loadConfig(mode, seq) {
  const form = configForm();
  form.append(pageTabs(mode, mode === "retrieval" ? memoryTabs : generalTabs));
  if (mode === "persona") {
    const profiles = await api("personas");
    if (seq !== navSeq) return;
    const select = h("select", {"aria-label":"选择人格", onInput: e => e.stopPropagation()}, profiles.items.map(p=>h("option", {value:p.id,selected:p.id===profiles.active_id},p.name)));
    const topBar = h("section", {class:"channel-summary"},
      h("div", {class:"header-actions"},
        h("div", {class:"scope-inline"}, select),
        button("切换",async()=>{
          if(dirty && !await confirmDialog("放弃未保存的配置", "有未保存的配置，切换将放弃这些修改。是否继续？", "确认继续"))return;
          const profile=profiles.items.find(p=>p.id===select.value);
          if(!await confirmDialog("切换人格", `将所有会话的当前角色切换为「${profile.name}」？`, "确认切换"))return;
          await api(`personas/${encodeURIComponent(profile.id)}/switch`,"POST",{revision:config.revision,persona_revision:profile.revision});
          dirty=false;await refresh();notify("当前人格已切换。");
        }),
        button("新增",()=>showEditor("新建人格",[
          editorField("id","档案标识","","text","小写字母或数字开头，可用 - 和 _"),editorField("name","角色名称",""),
          editorField("persona","核心人设","","textarea"),editorField("aliases","唤醒称呼","")
        ],async data=>{await api("personas","POST",{id:data.get("id"),name:data.get("name"),persona:data.get("persona"),
          aliases:data.get("aliases").split(/[,，\n]/).map(x=>x.trim()).filter(Boolean)});}))));
    setHeaderActions(saveButton());
    form.append(topBar, configSection("当前人格", "", [
      field("persona_name","角色名称"),field("aliases","唤醒称呼","text",{placeholder:"多个称呼用逗号分隔"}),
      field("persona","核心人设","textarea")]));
    setContent(form);
    return;
  }
  if (mode === "config") {
    setHeaderActions(saveButton());
    form.append(
      configSection("模型连接", "密钥保存在本机。", [
        field("workbuddy_url","接口地址","url"), field("workbuddy_key","接口密钥","password"),
        field("primary_model","主模型"), field("model_timeout_seconds","请求超时","number")]),
      configSection("任务分配", "", [
        field("chat_gateway_model","聊天模型","text",{placeholder:"多个模型用逗号分隔，按序回退"}),
        field("auxiliary_model","辅助模型"), field("reviewer_model","复核模型")]));
  } else if (mode === "runtime") {
    setHeaderActions(saveButton());
    form.append(
      configSection("运行心跳", "", [
        field("runtime_enabled","运行开关","checkbox"), field("background_concurrency","后台并发","number"),
        field("active_poll_seconds","活跃间隔","number"), field("sleeping_poll_seconds","空闲间隔","number"),
        field("inactive_after_seconds","空闲前等待","number"), field("retention_days","聊天保留期","number")]),
      configSection("每日作息", "重启唤醒 ≤ 常规唤醒 < 休息时间", [
        field("routine_enabled","作息开关","checkbox"), field("bedtime","休息时间","time"),
        field("reboot_wakeup","重启唤醒","time"), field("continuous_wakeup","常规唤醒","time")]));
  } else {
    const embBadge = config.settings.embedding_provider === "none" ? "关闭" : textLabel(status.embedding?.state || "disabled");
    const sync = button("同步索引", async()=>{
      if(!await confirmDialog("重新同步索引", "重新同步全部记忆索引？可能耗时数分钟，外部向量服务会重新计费。", "确认同步")) return;
      await api("embedding/reindex","POST",{});notify("已安排重新同步索引。");
    });
    const reason = h("small", {id:"sync-reason", class:"hint", "aria-live":"polite"});
    sync.setAttribute("aria-describedby", "sync-reason");
    setHeaderActions(sync, saveButton());
    form.append(
      configSection("语义检索", status.embedding?.error ? formatEmbeddingError(status.embedding.error) : "", [
        field("embedding_provider","向量来源","text",{options:[["none","关闭"],["local","本地模型"],["api","外部服务"]]}),
        field("local_embedding_model","本地模型"),field("embedding_download_allowed","允许首次下载","checkbox"),
        field("local_threads","线程数","number"),field("local_batch_size","批量大小","number"),
        field("embedding_url","接口地址","url"),field("embedding_model","向量模型"),
        field("embedding_key","接口密钥","password"),field("embedding_dimensions","向量维度","number")], embBadge));
    form.querySelector(".form-section").append(reason);
    const provider = form.elements.embedding_provider;
    const updateProvider = () => {
      for (const input of form.elements) {
        if (!input.name || input === provider) continue;
        const local = input.name.startsWith("local_") || input.name === "embedding_download_allowed";
        input.disabled = provider.value !== (local ? "local" : "api");
        input.closest(".field").hidden = input.disabled;
      }
      reason.textContent = status.preview_mode ? "预览模式无法同步索引。" :
        provider.value === "none" ? "启用并保存后可同步索引。" :
        provider.value !== config.settings.embedding_provider ? "请先保存向量来源。" : "";
      sync.disabled = Boolean(reason.textContent);
      reason.hidden = !sync.disabled;
    };
    provider.addEventListener("change", updateProvider);
    updateProvider();
  }
  setContent(form);
}

function mediaPreview(id, alt, className) {
  alt = alt || "表情包";
  const src = "/api/media/" + encodeURIComponent(id);
  const image = h("img", {class:className, src, alt, loading:"lazy"});
  return h("button", {type:"button", class:"thumbnail", "aria-label":"预览" + alt, onClick:() => {
    const dialog = h("dialog", {class:"lightbox", "aria-label":alt, onClose:() => dialog.remove()},
      h("img", {src, alt}),
      h("button", {type:"button", class:"icon-button", "aria-label":"关闭预览",
        onClick:() => dismiss(dialog)}, icon("close")));
    document.body.append(dialog);
    openDialog(dialog);
  }}, image);
}

let chatDraft = "", chatTimer;
const chatVoices = new Map();
function releaseChatVoices(keep = new Set()) {
  for (const [id, voice] of chatVoices) {
    if (keep.has(id)) continue;
    voice.controller.abort();
    if (voice.url) {
      voice.player.pause();
      voice.player.removeAttribute("src");
      voice.player.load();
      URL.revokeObjectURL(voice.url);
    }
    chatVoices.delete(id);
  }
}
function chatVoice(id) {
  // Reuse the player even when the sliding history window moves this row.
  if (chatVoices.has(id)) return chatVoices.get(id).node;
  const controller = new AbortController();
  const error = h("small", {class:"warning", role:"status"});
  const player = h("audio", {controls:true, hidden:true, "aria-label":"助手回复语音",
    onPlay:() => {
      for (const other of chatVoices.values()) {
        if (other.player !== player && other.url) other.player.pause();
      }
      error.textContent = "";
      toggle.textContent = "暂停播放";
    },
    onPause:() => { toggle.textContent = "语音播放"; },
    onEnded:() => { toggle.textContent = "语音播放"; },
    onError:() => { error.textContent = "无法播放，请检查音频格式。"; }});
  const toggle = button("语音播放", async () => {
    if (voice.url && !player.paused) {
      player.pause();
      return;
    }
    error.textContent = "";
    if (!voice.url) {
      toggle.textContent = "正在合成…";
      try {
        const blob = await api(`chat/messages/${encodeURIComponent(id)}/voice`, "POST", {},
          {audio:true, signal:controller.signal});
        if (controller.signal.aborted) return;
        voice.url = URL.createObjectURL(blob);
        player.src = voice.url;
        player.hidden = false;
      } catch (e) {
        if (!controller.signal.aborted) error.textContent = e.status ? e.message : "语音加载失败，请重试。";
        return;
      } finally {
        toggle.textContent = "语音播放";
      }
    }
    try { await player.play(); }
    catch (e) {
      if (!controller.signal.aborted) error.textContent = e.name === "NotAllowedError"
        ? "请点击播放器开始播放。" : "无法播放，请检查音频格式。";
    }
  });
  toggle.title = "朗读回复，最多 300 字";
  const node = h("div", {class:"chat-voice"}, toggle, player, error);
  const voice = {node, player, controller};
  chatVoices.set(id, voice);
  return node;
}
async function loadChat(seq) {
  const persona = config.settings.persona_name || "本地助手";
  const log = h("div", {class:"chat-log", role:"log", "aria-label":"聊天记录", tabIndex:0});
  const jump = button("回到底部", () => scrollToEnd(true), "jump");
  jump.hidden = true;
  log.addEventListener("scroll", () => {
    jump.hidden = log.scrollHeight - log.scrollTop - log.clientHeight < 60;
  });
  function scrollToEnd(smooth) {
    log.scrollTo({top:log.scrollHeight, behavior:smooth && !reducedMotion.matches ? "smooth" : "instant"});
    jump.hidden = true;
  }
  const input = h("textarea", {rows:2, maxLength:6000, required:true, value:chatDraft,
    placeholder:"输入消息…", "aria-label":"消息",
    onInput:event => { chatDraft = event.target.value; },
    onKeydown:event => {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
        event.preventDefault();
        if (!send.disabled) form.requestSubmit();
      }
    }});
  const send = h("button", {type:"submit", class:"primary", disabled:true}, "发送", icon("send"));
  const note = h("div", {class:"chat-note", role:"status"});
  const form = h("form", {class:"chat-compose", onSubmit:event => {
    event.preventDefault();
    const text = input.value.trim();
    if (!text || send.disabled) return;
    run(async () => {
      send.disabled = true;
      input.readOnly = true;
      clearTimeout(chatTimer);
      ++request;
      note.dataset.state = "sending";
      note.replaceChildren("正在发送…");
      try {
        await api("chat/messages", "POST", {text});
        if (chatDraft === input.value) chatDraft = "";
        if (seq !== navSeq) return;
        input.value = "";
        input.focus();
        jump.hidden = true;
        $("#notice").hidden = true;
      } finally {
        input.readOnly = false;
        if (seq === navSeq) await update();
      }
    });
  }}, input, h("div", {class:"composer-actions"},
    h("small", {}, "Enter 发送 · Shift+Enter 换行"), send));
  const states = {pending:"等待回复", running:"正在回复", retry_wait:"等待重试",
    needs_attention:"需要检查", failed_review:"回复失败", held:"等待发送"};
  function message(item) {
    const mine = item.role === "user";
    const state = states[item.status] || (item.status?.startsWith("skipped_") ? "未回复" : "");
    const time = item.time && new Date(item.time * 1000).toLocaleTimeString("zh-CN",
      {hour:"2-digit", minute:"2-digit", hour12:false});
    return h("article", {class:"chat-message" + (mine ? " mine" : "")},
      h("small", {title:date(item.time)}, mine ? "我" : persona, h("time", {}, time), state || null),
      h("div", {class:"bubble"}, item.sticker_id && item.text === "[图片]" ? null : item.text,
        item.sticker_id ? mediaPreview(item.sticker_id, "表情包", "chat-sticker") : null),
      item.role === "assistant" && item.can_voice ? chatVoice(item.id) : null);
  }
  let request = 0, previous = null;
  function renderStream(items) {
    // Preserve existing bubbles and announce only changed rows when polling.
    const follow = jump.hidden;
    const top = log.scrollTop;
    const keys = items.map(item => JSON.stringify(item));
    if (previous && keys.length === previous.length && keys.every((key, i) => key === previous[i])) return;
    releaseChatVoices(new Set(items.filter(item => item.can_voice).map(item => item.id)));
    if (!items.length) {
      log.replaceChildren(h("div", {class:"chat-welcome"}, icon("chat"), h("h2", {}, persona),
        h("p", {}, "聊天记录保存在本机。")));
    } else {
      if (!previous?.length || previous.length > items.length) log.replaceChildren();
      items.forEach((item, i) => {
        const row = log.children[i];
        if (!row) log.append(message(item));
        else if (previous[i] !== keys[i]) row.replaceWith(message(item));
      });
    }
    if (follow) scrollToEnd(Boolean(previous));
    else log.scrollTop = top;
    previous = keys;
  }
  function updateNote(canSend, waiting) {
    const state = status.preview_mode ? "preview" : canSend ? (waiting ? "waiting" : "ready")
      : !status.configured ? "setup" : !config.settings.runtime_enabled ? "paused" : "quiet";
    if (note.dataset.state === state) return;
    note.dataset.state = state;
    if (state === "preview") note.replaceChildren("预览模式仅可查看记录。");
    else if (state === "setup") note.replaceChildren("请先设置", h("a",{href:"#persona"},"人格"), "和", h("a",{href:"#config"},"模型连接"));
    else if (state === "paused") note.replaceChildren("运行已暂停", h("a",{href:"#runtime"},"前往设置"));
    else if (state === "quiet") note.replaceChildren("暂时无法收发，请检查作息或稍后重试。");
    else if (state === "waiting") note.replaceChildren(h("span", {class:"typing", "aria-hidden":"true"}), "等待回复…");
    else note.replaceChildren();
  }
  async function update() {
    const current = ++request;
    let data;
    try { data = await api("chat/messages"); }
    catch (error) {
      if (seq !== navSeq || current !== request) return;
      note.dataset.state = "error";
      note.replaceChildren("聊天记录加载失败", button("重试", update));
      throw error;
    }
    if (seq !== navSeq || current !== request) return;
    if (note.dataset.state === "error") $("#notice").hidden = true;
    send.disabled = !data.can_send || Boolean(status.preview_mode);
    const waiting = data.items.some(item => ["pending","running","retry_wait","held"].includes(item.status));
    updateNote(data.can_send, waiting);
    renderStream(data.items);
    if (!status.preview_mode && (waiting || (!data.can_send && status.configured && config.settings.runtime_enabled))) {
      chatTimer = setTimeout(() => { if (seq === navSeq) run(update); }, waiting ? 1500 : 5000);
    }
  }
  setContent(h("section", {class:"studio"},
    h("div", {class:"studio-heading"}, h("h2", {}, icon("chat"), persona), h("small", {}, "最近 80 条消息")),
    h("div", {class:"stream"}, log, jump), note, form));
  await update();
}

function showEditor(title, fields, save, submitLabel="保存") {
  $("#edit-title").textContent = title; $("#edit-error").textContent = "";
  $("#edit-form").querySelector('[type="submit"]').textContent=submitLabel;
  const container = $("#edit-fields");
  container.replaceChildren(...visibleChildren(fields));
  const first = container.querySelector(':is(input, textarea, select):enabled:not([type="hidden"])');
  if (first) first.autofocus = true;
  $("#edit-form").onsubmit = async(event)=>{
    event.preventDefault(); event.submitter.disabled = true;
    try {
      await save(new FormData(event.currentTarget));
      await dismiss($("#editor"));
      await refresh();
      notify("修改已保存。");
    } catch (error) {
      if ($("#editor").open) $("#edit-error").textContent = error.message || "保存失败，请重试。";
      else notify(error.message, true);
    }
    finally { event.submitter.disabled=false; }
  };
  openDialog($("#editor"));
}
const editorField = (name,title,value,type="text",placeholder="") => h("label", {class:"field"}, title,
  h(type==="textarea" ? "textarea" : "input",{name,value,required:name!=="tags",
    placeholder:placeholder || (["tags","aliases"].includes(name) ? "用逗号分隔" : ""),
    ...(type==="textarea"?{rows:5}:{type})}));
function dynamicsBounds(key) {
  if (key.endsWith("half_life")) return {min:1,max:365000*86400};
  if (key === "detail_ratio") return {min:.001,max:.999};
  if (key.endsWith("detail_protection")) return {min:0,max:.999};
  if (key === "recall_threshold") return {min:0,max:1};
  if (key === "recall_bias") return {min:-32,max:32};
  return {min:0,max:16};
}
const dynamicsGroups = [
  ["记忆半衰期", {
    minimum_half_life:"最短半衰期", maximum_half_life:"最长半衰期",
    meaning_influence:"意义影响", consolidation_influence:"巩固影响",
    emotional_influence:"情绪影响", interference_influence:"干扰影响",
  }],
  ["情绪平复", {
    emotion_half_life:"基准半衰期", emotion_minimum_half_life:"最短半衰期",
    emotion_maximum_half_life:"最长半衰期", emotion_meaning_influence:"意义影响",
  }],
  ["细节保留", {
    detail_ratio:"保留比例", emotion_detail_protection:"情绪保护",
    consolidation_detail_protection:"巩固保护", interference_detail_influence:"干扰影响",
  }],
  ["记忆检索", {
    significance_weight:"意义权重", emotion_weight:"情绪权重", cue_weight:"线索权重",
    recency_weight:"时效权重", recall_weight:"巩固权重", interference_weight:"干扰权重",
    recall_bias:"阈值偏移", recall_threshold:"触发阈值",
  }],
];
function dynamicsPanel(layer, value) {
  return h("details", {class:"panel"}, h("summary", {}, `${textLabel(layer)} · 曲线与检索参数`),
    dynamicsGroups.map(([title, fields]) => h("section", {class:"policy-group"}, h("h3", {}, title),
      h("div", {class:"filter-bar"}, Object.entries(fields).map(([key, label]) =>
        numberField(label, {step:"any", required:true, ...dynamicsBounds(key),
          "data-dynamics-layer":layer, "data-key":key, value:value.dynamics?.[key] ?? config.memory_dynamics_defaults[key]},
        key.endsWith("half_life") ? "秒" : null))))));
}
function renderMemorySettings(v2, factualLayers) {
  const policies = config.settings.memory_policies || {};
  const visiblePolicyLayers = Object.entries(policies);
  const policyForm = h("form",{id:"page-form",class:"policies",onInput:()=>{dirty=true;},onSubmit:event=>{event.preventDefault();run(async()=>{
    const next=structuredClone(policies);
    for(const [layer] of visiblePolicyLayers){
      if(!["core","context"].includes(layer)){
        next[layer].strategy=policyForm.elements[`strategy_${layer}`].value;
        const value=policyForm.elements[`half_${layer}`].value;
        next[layer].half_life_minutes=value===""?null:Number(value);
      }
      if(layer==="context")next[layer].window_batches=Number(policyForm.elements.window_context.value);
      if(factualLayers.includes(layer)){
        if(v2){
          next[layer].curve_shape=policyForm.elements[`curve_${layer}`].value;
        }
        next[layer].forget_threshold=Number(policyForm.elements[`forget_${layer}`].value)/100;
        next[layer].reinforcement_gain=Number(policyForm.elements[`reinforce_${layer}`].value)/100;
        next[layer].merge_recall_gain=Number(policyForm.elements[`merge_${layer}`].value)/100;
        if(v2)next[layer].spacing_half_life_minutes=Number(policyForm.elements[`spacing_${layer}`].value);
        if(layer==="recent")for(const key of ["distilled_secondary_days","distilled_important_days"])
          next[layer][key]=Number(policyForm.elements[key].value);
      }
      if(v2 && !["core","context"].includes(layer)){
        next[layer].dynamics={...next[layer].dynamics};
        for(const input of policyForm.querySelectorAll(`[data-dynamics-layer="${layer}"]`))next[layer].dynamics[input.dataset.key]=Number(input.value);
      }
    }
    await saveConfig({memory_policies:next,
      memory_deleted_retention_days:Number(policyForm.elements.deleted_retention.value),
      memory_relation_expansion:policyForm.elements.memory_relation_expansion.checked,
      memory_relation_depth:Number(policyForm.elements.memory_relation_depth.value)});dirty=false;await loadMemories();
    notify(status.preview_mode?"预览记忆策略已保存。":"记忆策略已保存。");
  },event.submitter);}},
    ...visiblePolicyLayers.map(([layer,value])=>h("div",{class:"filter-bar"},h("strong",{},textLabel(layer==="context"?"recent_batches":layer)),
      ["core","context"].includes(layer)?h("span",{class:"hint"},layer==="core"?"全量读取，不衰减":"保留话题判断与发送记录"):
        h("label",{class:"field"},"读取倾向",h("select",{name:`strategy_${layer}`},[["relevance","相关性优先"],["recency","时效优先"],["importance","重要性优先"]].map(([key,label])=>h("option",{value:key,selected:key===value.strategy},label)))),
      !["core","context"].includes(layer) && numberField(v2 ? "基准半衰期" : "半衰期",
        {name:`half_${layer}`,min:1,max:5256000,step:"any",value:value.half_life_minutes ?? ""}, "分钟"),
      layer === "context" && numberField("保留批数", {name:"window_context",min:1,max:50,value:value.window_batches}))),
    ...factualLayers.filter(layer=>policies[layer]).map(layer=>h("fieldset",{class:"panel"},
      h("legend",{},`${textLabel(layer)} · 遗忘与增强`),h("div",{class:"filter-bar"},
        [["forget","遗忘阈值","forget_threshold",99.99],
         ["reinforce","强调增幅","reinforcement_gain",100],
         ["merge","合并增幅","merge_recall_gain",100]].map(([name,label,key,max]) =>
          numberField(label, {name:`${name}_${layer}`,min:0,max,step:"any",value:policies[layer][key]*100},
            "%", name === "forget" ? "设为 0 可关闭自动遗忘。" : null)),
        v2 && h("label",{class:"field"},"遗忘曲线",h("select",{name:`curve_${layer}`},
          [["exponential","单指数衰减"],["dual","双阶段衰减"]].map(([key,label]) =>
            h("option",{value:key,selected:key===(policies[layer].curve_shape||"exponential")},label)))),
        v2 && numberField("确认间隔尺度", {name:`spacing_${layer}`,min:1,max:10080,step:"any",
          value:policies[layer].spacing_half_life_minutes}, "分钟")),
      layer === "recent" && h("section", {class:"policy-group"}, h("h3", {}, "提炼后原记忆的半衰期"),
        h("div", {class:"filter-bar"}, [
          ["distilled_secondary_days", v2 ? "下限" : "提炼为次要"],
          ["distilled_important_days", v2 ? "上限" : "提炼为重要"]].map(([name,label]) =>
            numberField(label, {name,min:1,max:36500,step:"any",value:policies.recent[name]}, "天")))))),
    v2 && visiblePolicyLayers.filter(([layer]) => !["core","context"].includes(layer))
      .map(([layer,value]) => dynamicsPanel(layer, value)),
    configSection("关联检索与保留", "", [
      h("label",{class:"check-field"},h("input",{name:"memory_relation_expansion",type:"checkbox",checked:config.settings.memory_relation_expansion}),"关联召回"),
      h("label",{class:"field"},"最大跳数",h("select",{name:"memory_relation_depth"},[1,2,3].map(value=>h("option",{value,selected:value===config.settings.memory_relation_depth},`${value} 跳`)))),
      numberField("删除后保留期", {name:"deleted_retention",min:1,max:365,required:true,value:config.settings.memory_deleted_retention_days??7}, "天"),
    ]));
  setHeaderActions(saveButton());
  setContent(pageTabs("memory-settings", memoryTabs), policyForm);
}

function moodPanel(mood, fractionField) {
  const emotionLabels=mood?.emotion_labels || {};
  const profileFields=(values={},arousal=null)=>[
    h("details",{},h("summary",{},"情绪分量"),
      h("div",{class:"filter-bar"},Object.entries(emotionLabels).map(([key,label])=>fractionField(`emotion_${key}`,label,values[key]??0)))),
    numberField("激动程度", {name:"arousal",min:0,max:1,step:"any",value:arousal??""})];
  const readProfile=form=>({emotions:Object.fromEntries(Object.keys(emotionLabels).map(key=>[key,Number(form.get(`emotion_${key}`))]).filter(([,value])=>value>0)),
    arousal:form.get("arousal")===""?null:Number(form.get("arousal"))});
  const describeEmotions=values=>Object.entries(values||{}).filter(([,value])=>value>=.005)
    .map(([key,value])=>`${emotionLabels[key]||key} ${Math.round(value*100)}%`).join(" · ")||"未记录具体类别";
  return panel(
      h("div",{class:"panel-heading"},h("h2",{},"当前心情"),h("div",{class:"mood-summary-pills"},
        h("span",{class:"metric-pill"},"方向",h("strong",{},mood.valence.toFixed(2))),
        h("span",{class:"metric-pill"},"强度",h("strong",{},`${Math.round(mood.intensity*100)}%`)),
        h("span",{class:"metric-pill"},"半衰期",h("strong",{},mood.half_life_minutes == null ? "—" : `${mood.half_life_minutes} 分钟`)))),
      h("div",{class:"metric-grid"},
        metricCard("正向情绪", mood.positive),
        metricCard("负向情绪", mood.negative, mood.negative > 0.4 ? "low" : "calm"),
        metricCard("整体强度", mood.intensity, "calm"),
        ...(mood.arousal!=null ? [metricCard("激动程度", mood.arousal, "mid")] : [])),
      h("div",{class:"metric-meta-row"},
        h("span",{},`具体感受：${describeEmotions(mood.emotions)}`),
        h("span",{},`最近变化：${date(mood.updated_at)}`)),
      h("details",{class:"metrics-details",open:true},h("summary",{},"最近变化依据"),...(mood.changes?.length?mood.changes.map(change=>
        h("div",{},h("p",{class:"item-text"},`${change.kind==="explicit_recall"?"主动回想：":change.kind==="chat"?"聊天互动：":""}${change.reason || "未记录原因"}`),
          h("p",{class:"hint"},`${date(change.time)}${change.memory_id?` · 关联记忆 · 版本 ${change.memory_revision ?? "—"}`:""}`))):[h("p",{class:"hint"},"暂无近期变化依据")])),
      h("div",{class:"item-actions"},
        button("调整",()=>showEditor("调整当前心情",[fractionField("valence","情绪方向",mood.valence,-1,1),fractionField("intensity","情绪强度",mood.intensity),...profileFields(mood.emotions,mood.arousal)],
          form=>api("mood","POST",{revision:config.revision,operation_id:crypto.randomUUID(),valence:Number(form.get("valence")),intensity:Number(form.get("intensity")),...readProfile(form)}))),
        button("恢复平静",async()=>{if(!await confirmDialog("恢复平静", "确定重置当前心情并恢复平静？", "确认重置"))return;await api("mood","POST",{revision:config.revision,operation_id:crypto.randomUUID(),reset:true});await loadMemories();})));
}

function memoryHeader() {
  const members = page === "members";
  return h("div", {class:"bar-split memory-header"},
    pageTabs(page, memoryViews),
    h("div", {class:"header-actions"},
      members ? scopeSelect(false, loadRecords) : !showMood && scopeSelect(true, loadMemories),
      h("a", {href:"#memory-settings"}, icon("settings"), "记忆设置")));
}

async function renderMemories(seq, requestedOffset) {
  const v2=config.memory_schema_version===2;
  const factualLayers=v2?["recent","long_term"]:["recent","secondary","important"];
  if (page === "memory-settings") {
    renderMemorySettings(v2, factualLayers);
    return requestedOffset;
  }
  const layerOptions=["core","feeling","context","recent_batches",...factualLayers];
  const fractionField=(name,label,value,min=0,max=1)=>numberField(label, {name,min,max,step:"any",value,required:true});
  const moodOnly = v2 && showMood;
  const filters = {query:memoryQuery};
  if (memoryTier) filters.tier = memoryTier;
  const {data, nextOffset} = moodOnly
    ? {data:await api("mood"), nextOffset:requestedOffset}
    : await fetchPage("memories", filters, requestedOffset, seq);
  if (seq !== navSeq) return;
  const search = h("form", {class:"filter-bar", onSubmit:event => {
    event.preventDefault();
    memoryQuery = search.elements.query.value;
    memoryTier = search.elements.tier.value;
    offset = 0;
    run(loadMemories);
  }}, h("input", {name:"query", type:"search", value:memoryQuery, placeholder:"搜索内容或人物", "aria-label":"检索内容"}),
    h("select", {name:"tier", "aria-label":"记忆层级"}, [["","全部层级"],...layerOptions.map(value=>[value,textLabel(value)])]
      .map(([value,label])=>h("option",{value,selected:value===memoryTier},label))),
    h("button",{type:"submit"},"筛选"));
  const toolbar = h("div", {class:"bar-split memory-tools"},
    h("div", {class:"memory-filters", role:"group", "aria-label":"记忆筛选"},
      button("全部记忆", () => { showMood=false; memoryTier=""; offset=0; return loadMemories(); }, "", !moodOnly && memoryTier!=="core"),
      button("核心记忆", () => { showMood=false; memoryTier="core"; offset=0; return loadMemories(); }, "", !moodOnly && memoryTier==="core"),
      v2 ? button("当前心情", () => { showMood=true; return loadMemories(); }, "", moodOnly) : null),
    moodOnly ? null : search);
  if (moodOnly) {
    setContent(memoryHeader(), toolbar, moodPanel(data, fractionField));
    return nextOffset;
  }
  const scopeBadge = item => scopes.memories === "all" && item.tier !== "core" && item.group_id
    ? h("span", {class:"badge subtle"}, formatScope(item.group_id)) : null;
  const items = data.items.map(item=>item.tier==="context"?h("article",{class:"panel memory-item"},
    h("div",{class:"item-meta"},h("span",{class:"badge"},item.display_name||item.user_id),scopeBadge(item),h("span",{},date(item.time)),
      item.role==="assistant"?h("span",{},"已发送"):null),
    h("p",{class:"item-text"},item.recalled?"[已撤回]":item.text||"[图片或其他消息]")):
    item.tier==="recent_batches"?h("article",{class:"panel memory-item"},
    h("div",{class:"item-meta"},h("span",{class:"badge"},"最近批次"),scopeBadge(item),h("span",{},date(item.created_at)),h("span",{},textLabel(item.state))),
    h("h3",{},"本批消息"),item.messages.map(message=>h("p",{class:"item-text"},
      `${message.display_name || message.nickname || message.user_id || "未知"}：${message.recalled?"[已撤回]":message.text || "[图片或其他消息]"}`)),
    item.reason?h("p",{class:"hint"},item.reason):null,
    h("h3",{},"回复情况"),item.replies.length?item.replies.map(reply=>h("div",{},
      h("p",{class:"hint"},reply.send_status==="sent"?"已发送":textLabel(reply.state)),
      reply.segments.map(segment=>h("p",{class:"item-text"},segment.type==="text"?segment.data.text:"[图片或其他内容]")))):
      h("p",{class:"hint"},item.already_answered.length?"重复补问，已有回复":item.state==="succeeded"?"本批保持沉默":"等待判断")):
    h("article",{class:"panel memory-item"},
    h("div",{class:"item-meta"},
      h("span",{class:"badge"},textLabel(item.tier)),
      scopeBadge(item),
      h("span",{},item.tier==="core"?"角色共用":item.subject_id ? item.subject_id : "会话记忆"),
      h("span",{},`版本 ${item.revision ?? "—"}`),
      h("span",{},date(item.updated_at))),
    h("p",{class:"item-text"},item.content), tagChips(item.tags),
    factualLayers.includes(item.tier)&&item.memory_remaining!=null ? metricSummary("记忆剩余", item.memory_remaining, [
      ["半衰期", item.memory_half_life_minutes==null?"不衰减":`${(item.memory_half_life_minutes/1440).toFixed(2)} 天`],
      ["", item.memory_protected?"人工保护":"分层维护"],
    ]) : null,
    item.dynamics_version===2 ? h("details",{class:"metrics-details"},h("summary",{},"记忆指标"),
      h("div",{class:"metric-grid"},
        metricCard("意义", item.meaning_strength),
        metricCard("细节", item.detail_integrity),
        metricCard("情绪残留", item.emotional_residue, "calm"),
        metricCard("巩固", item.consolidation),
        metricCard("干扰", item.interference, item.interference > 0.4 ? "low" : "calm")),
      h("div",{class:"metric-meta-row"},
        item.memory_retention_status ? h("span",{},item.memory_retention_status==="active"?`预计达到阈值：${date(item.memory_threshold_at)}`:
          ({protected:"人工保护，不自动遗忘",disabled:"未启用自动遗忘",no_decay:"当前不衰减",reached:"已达遗忘阈值",out_of_range:"超出日期范围",unavailable:"不参与读取"})[item.memory_retention_status]) : null,
        item.memory_retention_status ? h("span",{},`最近增强：${item.memory_last_reinforced_at==null?"暂无":date(item.memory_last_reinforced_at)}`) : null)) : null,
    ...[["distillation_sources","提炼来源"],["distillation_targets","提炼要点"]].map(([key,label])=>
      item[key]?.length?h("details",{},h("summary",{},`${label} · ${item[key].length}`),
        ...item[key].map(link=>h("div",{},h("p",{class:"hint"},`原版本 ${link.revision ?? "—"} · ${date(link.created_at)} · ${link.current?"版本一致":"记录已变化，保留原提炼关系"}`),
          h("p",{class:"item-text"},link.content || "原版本内容不在此展示。")))):null),
    item.relations?.length?h("details",{},h("summary",{},`记忆关联 · ${item.relations.length}`),
      ...item.relations.map(link=>h("div",{},
        h("p",{class:"hint"},({duplicate:"内容重复",correction:"前后纠正",related:"相关经历"})[link.kind] || "记忆关联"),
        h("p",{class:"item-text"},link.summary),
        h("p",{class:"item-text"},`关联原文：${(link.source_id===item.id?link.target_content:link.source_content) || "—"}`),
          h("p",{class:"hint"},`版本 ${link.source_revision ?? "—"} / ${link.target_revision ?? "—"} · 修改原记忆后关联失效`)))):null,
    h("div",{class:"item-actions"},button("编辑",()=>showEditor("编辑记忆",[
      editorField("content","记忆内容",item.content,"textarea"), editorField("tags","标签",item.tags.join("，")),
      ...(item.tier==="feeling"?[]:[h("label",{class:"field"},"层级",h("select",{name:"tier"},
        (item.tier==="core"?["core"]:factualLayers).map(value=>h("option",{value,selected:value===item.tier},textLabel(value)))))]),
        ...(item.dynamics_version===2?[fractionField("significance","初始意义强度",item.initial_meaning_strength)]:[])],
      form=>{
        const changes={revision:item.revision,content:form.get("content"),tags:String(form.get("tags")).split(/[,，]/).map(x=>x.trim()).filter(Boolean)};
        if(form.has("tier"))changes.tier=form.get("tier");
        if(form.has("significance") && Number(form.get("significance"))!==item.initial_meaning_strength)changes.significance=Number(form.get("significance"));
        return api("memories/"+item.id,"PATCH",changes);
      })),
      button("删除",async()=>{if(await confirmDialog("删除记忆", "删除这条记忆？已删除内容不会被旧的后台结果恢复。", "确认删除")){await api(`memories/${item.id}?revision=${item.revision}`,"DELETE");await loadMemories();}},"danger"))));
  setContent(
    memoryHeader(), toolbar,
      ...(memoryTier==="core"?[panel(h("div",{class:"panel-heading"},h("h2",{},"核心记忆"),
        button("新增",()=>showEditor("新增核心记忆",[editorField("content","记忆内容","","textarea")],
          form=>api("memories","POST",{config_revision:config.revision,content:form.get("content"),tier:"core"})))),
        h("a",{href:"#persona"},"编辑核心人设 →"))]:[]),
      h("div",{class:"memory-list"},items.length?items:empty("尚无符合条件的记忆")),
      pager(data.total, nextOffset));
  return nextOffset;
}
function readFileAsBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(new Error("读取文件失败"));
    reader.readAsDataURL(file);
  });
}
async function importCuratedStickers(files) {
  const seq = navSeq;
  const list = [...files].filter(Boolean);
  if (!list.length) return;
  let imported = 0;
  const failures = [];
  for (let i = 0; i < list.length; i++) {
    const file = list[i];
    if (seq === navSeq) notify(`正在导入第 ${i + 1}/${list.length} 张：${file.name}`);
    try {
      const content_base64 = await readFileAsBase64(file);
      await api("stickers/import", "POST", {filename: file.name, content_base64});
      imported++;
    } catch (error) {
      failures.push(`${file.name}：${formatError(error.message)}`);
    }
  }
  if (seq !== navSeq) return;
  stickerCollection = "curated";
  stickerCategory = "";
  offset = 0;
  await loadStickers();
  if (failures.length) {
    notify(`已导入 ${imported} 张，失败 ${failures.length} 张（${failures[0]}）`, true);
  } else {
    notify(`已导入 ${imported} 张精选表情包`);
  }
}
function stickerSettingsForm(item) {
  if (!item?.settings?.length) return panel(h("p", {}, "当前表情包插件没有可修改的设置。"),
    item && capabilityHints(item),
    h("a", {class:"action", href:"#capabilities"}, "管理能力"));
  const form = configForm(changes => saveSkillSettings(item, changes), item.config, "表情包设置已保存。");
  form.append(configSection("自动收集上限", "精选库不受限制。", skillSettingsFields(item)));
  setHeaderActions(saveButton());
  return form;
}
async function renderStickers(seq, nextOffset) {
  if (stickerPlugin && !stickerPlugin.active) {
    setContent(h("p", {class:"connection-notice"}, "表情包库已停用，启用后可查看收藏。"),
      stickerSettingsForm(stickerPlugin));
    return 0;
  }
  const tabs = h("div", {class:"record-tabs"}, [
    ["auto", "自动收集"], ["curated", "精选库"], ["settings", "设置"],
  ].map(([key, title]) => button(title, async () => {
    if (stickerCollection === key) return;
    if (dirty && !await confirmDialog("放弃未保存的修改", "设置尚未保存，切换将放弃修改。是否继续？", "确认切换")) return;
    if (seq !== navSeq) return;
    dirty = false;
    stickerCollection = key;
    stickerCategory = "";
    offset = 0;
    await loadStickers();
  }, stickerCollection === key ? "active" : "", stickerCollection === key)));
  if (stickerCollection === "settings") {
    setContent(tabs, stickerSettingsForm(stickerPlugin));
    return 0;
  }
  const params = new URLSearchParams({offset:nextOffset, limit:50, collection:stickerCollection});
  if (stickerCategory) params.set("category", stickerCategory);
  const catParams = new URLSearchParams({collection:stickerCollection});
  let [result, categories] = await Promise.all([
    api("stickers?" + params),
    api("sticker-categories?" + catParams),
  ]);
  if (seq !== navSeq) return;
  const missingCategory = stickerCategory && !categories.items.some(item => item.name === stickerCategory);
  const lastOffset = lastPageOffset(result.total);
  if (missingCategory || nextOffset > lastOffset) {
    nextOffset = missingCategory ? 0 : lastOffset;
    if (missingCategory) params.delete("category");
    params.set("offset", nextOffset);
    result = await api("stickers?" + params);
    if (seq !== navSeq) return;
    if (missingCategory) stickerCategory = "";
  }
  const counts = result.counts || {};
  const select = h("select", {"aria-label":"表情包类别", onChange:() => {stickerCategory = select.value; offset = 0; run(loadStickers);}},
    h("option", {value:""}, "全部类别"),
    categories.items.map(item => h("option", {value:item.name, selected:item.name === stickerCategory}, `${item.name || "未分类"} · ${item.count ?? 0}`)));
  const fileInput = h("input", {
    type: "file",
    accept: "image/png,image/jpeg,image/webp,image/gif",
    multiple: true,
    hidden: true,
    onChange: async () => {
      const files = fileInput.files;
      if (!importButton.disabled && files && files.length) await run(() => importCuratedStickers(files), importButton);
      fileInput.value = "";
    },
  });
  const importButton = h("button", {type:"button", class:"primary", onClick:() => fileInput.click()}, "导入");
  importButton.disabled = result.can_import === false;
  const importReason = importButton.disabled && stickerCollection === "curated" && result.import_reason;
  importButton.title = importReason || "";
  const items = result.items.map(item => {
    const isCurated = item.collection === "curated";
    const moveAction = isCurated
      ? button("移至自动", async () => {
          if (await confirmDialog("移至自动收集", "移出精选后将参与自动容量淘汰，确定继续？", "确认移出")) {
            await api(`stickers/${item.id}/collection`, "POST", {revision: item.revision, collection: "auto"});
            await loadStickers();
          }
        })
      : button("加入精选", async () => {
          await api(`stickers/${item.id}/collection`, "POST", {revision: item.revision, collection: "curated"});
          notify("已加入精选库");
          await loadStickers();
        });
    return h("article", {class:"panel sticker"},
      mediaPreview(item.id, item.meaning || item.category, "sticker-image"),
      h("h3", {}, item.category),
      h("p", {}, item.meaning),
      h("p", {}, date(item.collected_at)),
      h("div", {class:"item-actions"},
        moveAction,
        button("编辑", () => showEditor("编辑表情包", [
          editorField("category", "类别", item.category),
          editorField("meaning", "含义", item.meaning, "textarea"),
          editorField("tags", "标签", item.tags.join("，")),
        ], form => api("stickers/" + item.id, "PATCH", {
          revision: item.revision,
          category: form.get("category"),
          meaning: form.get("meaning"),
          tags: String(form.get("tags")).split(/[,，]/).map(x => x.trim()).filter(Boolean),
        }))),
        button("删除", async () => {
          if (await confirmDialog("移除表情包", "确定移除这张表情包？", "确认移除")) {
            await api(`stickers/${item.id}?revision=${item.revision}`, "DELETE");
            await loadStickers();
          }
        }, "danger")));
  });
  setContent(
    stickerCollection === "curated" && fileInput,
    h("div", {class:"bar-split"}, tabs,
      h("small", {}, `自动 ${counts.auto ?? 0} · 精选 ${counts.curated ?? 0}`),
      h("div", {class:"filter-bar"}, scopeSelect(false, loadStickers), select,
        stickerCollection === "curated" && importButton)),
    importReason && h("p", {class:"warning"}, importReason),
    items.length ? h("div", {class:"sticker-grid"}, items) : empty(stickerCollection === "curated" ? "精选库为空" : "暂无自动收集的表情包"),
    pager(result.total, nextOffset));
  return nextOffset;
}
function memberNameEditor(item, allScopes, seq, nameInputs) {
  const input = h("input", {type:"text", value:item.preferred_name || "", maxLength:64,
    placeholder:"留空保存可清除", "aria-label":`${formatScope(item.group_id)} ${item.user_id} 的常用称呼`});
  if (!nameInputs.has(item.user_id)) nameInputs.set(item.user_id, []);
  const matching = nameInputs.get(item.user_id);
  matching.push(input);
  const save = h("button", {type:"submit"}, "保存");
  return h("form", {class:"member-name", onSubmit:event => {
    event.preventDefault();
    if (save.disabled) return;
    run(async () => {
      const body = {preferred_name:input.value.trim()};
      if (!allScopes) body.group_id = item.group_id;
      const submitted = matching.map(field => [field, field.value]);
      const result = await api("members/" + encodeURIComponent(item.user_id), "PATCH", body);
      if (seq !== navSeq) return;
      for (const [field, value] of submitted) {
        if (field.value === value) field.value = result.preferred_name;
      }
      notify(result.preferred_name ? "已保存常用称呼" : "已清除常用称呼");
    }, save);
  }}, input, save);
}
async function renderRecords(seq, requestedOffset) {
  const resource = page === "members" ? "members" : recordType;
  const filters = resource === "jobs" && jobState ? {state:jobState} : {};
  const [{data:result, nextOffset}, summary] = await Promise.all([
    fetchPage(resource, filters, requestedOffset, seq),
    resource==="jobs" ? api("jobs/summary") : null]);
  if (seq !== navSeq) return;
  let headings, rows;
  if (resource==="events") {
    headings=["时间","类型","摘要","详情"];
    rows=result.items.map(item=>[date(item.time),textLabel(item.kind),formatError(item.summary || item.reason || item.message),
      formatEventDetails(item.details) || "—"]);
  } else if(resource==="messages") {
    headings=["时间","发送者","内容"];
    rows=result.items.map(item=>[date(item.time),[item.message.display_name, item.user_id].filter(Boolean).join(" · ") || "—",
      h("div",{},h("p",{class:"item-text"},item.message.text || "[图片或其他消息]"), item.recalled ? h("span",{class:"badge"},"已撤回") : null)]);
  } else if(resource==="members") {
    const allScopes = scopes.members === "all";
    const nameInputs = new Map();
    const ownerId = config?.settings?.owner_id || "";
    headings=["用户标识","当前昵称",allScopes ? "全局称呼" : "本会话称呼","昵称历史"];
    rows=result.items.map(item=>{
      const isLocalOwner = item.user_id === "web:local";
      const isBoundOwner = Boolean(item.bound_owner || (ownerId && item.user_id === ownerId));
      const idCell = isLocalOwner
        ? h("div",{},h("span",{class:"inline-id"},h("strong",{},"主人")),
            ownerId ? h("span",{class:"row-note"},"已绑定 " + ownerId) : null)
        : h("div",{},
            isBoundOwner ? h("span",{class:"inline-id"},item.user_id,h("span",{class:"badge"},"主人")) : item.user_id,
            allScopes ? h("span",{class:"row-note"},(item.scopes || [item.group_id]).map(formatScope).join(" · ")) : null);
      const nameCell = isBoundOwner
        ? h("span",{class:"muted"},item.preferred_name ? `同步自主人：${item.preferred_name}` : "同步自主人称呼")
        : memberNameEditor(item, allScopes, seq, nameInputs);
      return [idCell, item.display_name || item.nickname || "—", nameCell, (item.aliases || []).join("、") || "—"];
    });
    setContent(memoryHeader(), table(headings, rows, "暂无成员", true), pager(result.total ?? rows.length, nextOffset));
    return nextOffset;
  } else {
    headings=["时间 / 类型","状态","最近情况","操作"];
    rows=result.items.map(item=>[h("div",{},textLabel(item.kind),h("p",{class:"hint"},date(item.created_at))),item.kind==="delivery"&&item.state==="held"?"等待发送":textLabel(item.state),
      h("div",{},formatError(item.last_error),h("p",{class:"hint"},`已领取 ${item.attempts ?? 0} 次 · 失败 ${item.failed_rounds ?? 0} 轮`
        + (item.content_corrections ? ` · 内容复核 ${item.content_corrections} 轮` : "")),
        item.failure_history?.length ? h("details",{},h("summary",{},"处理明细"),
          h("ul",{},item.failure_history.map(note=>h("li",{},`${date(note.time)} · ${textLabel(note.stage)} · ${formatError(note.reason)}`)))) : null),
      ["needs_attention","retry_wait"].includes(item.state)?button("重试",async()=>{await api(`jobs/${item.id}/retry`,"POST",{});await loadRecords();}):"—"]);
  }
  const jobControls = resource==="jobs" ? [
    h("div",{class:"scope-inline"},h("select",{"aria-label":"任务状态",onChange:event=>{jobState=event.target.value;offset=0;run(loadRecords);}},["","pending","running","retry_wait","succeeded","stopped"].map(value=>
      h("option",{value,selected:value===jobState},value?textLabel(value):"全部状态")))),
    button("全部重试",async()=>{
      if(!await confirmDialog("全部重试", "确定将全部等待重试的任务重新排队？", "确认重试")) return;
      const {requeued}=await api("jobs/retry-all","POST",{});
      if(recordType==="jobs" && page==="records"){offset=0;await loadRecords();}
      notify(requeued ? `已将 ${requeued} 项任务重新排队` : "暂无可重试的任务");
    }),
  ] : [];
  const counts = summary?.items.length ? h("details",{class:"popover-details"},
    h("summary",{},`故障汇总 · ${summary.items.reduce((acc,x)=>acc+x.retrying+x.stopped,0)}`),
    h("div",{class:"popover-panel"},table(["故障原因","等待重试","已停止"],
      summary.items.map(item=>[item.category,item.retrying,item.stopped])))) : null;
  const totalCount = result.total ?? result.items.length;
  const recordScope = resource === "messages" ? h("div", {class:"scope-inline"}, scopeSelect(false, loadRecords)) : null;
  const tabs = h("div", {class:"record-tabs"}, [["events","运行事件"], ["jobs","后台任务"], ["messages","聊天记录"]]
    .map(([key,title]) => button(title, async () => {
      recordType = key; offset = 0; await loadRecords();
    }, "", resource === key)));
  const topBar = h("div", {class:"bar-split"}, tabs, h("div", {class:"header-actions"}, recordScope, counts, ...jobControls));
  setContent(topBar, table(headings, rows), pager(totalCount, nextOffset));
  return nextOffset;
}
const instantPages = new Set(["config", "runtime", "retrieval", "memory-settings"]);
// All filter changes and page turns share the same generation as navigation.
const loadMemories = () => ["memories","memory-settings"].includes(page) && refresh({viewOnly:true});
const loadStickers = () => page === "stickers" && refresh({viewOnly:true});
const loadRecords = () => ["members","records"].includes(page) && refresh({viewOnly:true});

async function refresh({force = true, viewOnly = false, nextOffset = offset, capabilityTarget} = {}) {
  const seq = ++navSeq;
  clearTimeout(chatTimer);
  releaseChatVoices();
  for (const control of document.querySelectorAll(".pager button:enabled")) {
    control.dataset.pending = "true";
    control.disabled = true;
  }
  $("#content").setAttribute("aria-busy","true");
  try {
    const fresh = !force && config && status && (Date.now() - coreLoadedAt < 8000);
    if (!viewOnly && !fresh) {
      const [nextConfig,nextStatus] = await Promise.all([
        api("config"), api("status"), force ? loadActivityNavigation(true, seq) : null,
      ]);
      if (seq !== navSeq) return;
      [config,status] = [nextConfig,nextStatus];
      coreLoadedAt = Date.now();
    }
    if (seq !== navSeq) return;
    if (page === "stickers" && !pages.stickers) {
      history.replaceState(null, "", "#capabilities");
      return navigate();
    }
    if (page.startsWith("activity-") && !activityPlugins[page]) {
      history.replaceState(null, "", "#activities");
      return navigate();
    }
    if (["memories","records","members","stickers"].includes(page)) conversationChoices(page === "memories");
    const environment = $("#environment");
    environment.hidden = !status.preview_mode;
    environment.textContent = status.preview_mode ? "预览模式 · 使用测试配置，已关闭外部通道和消息发送。" : "";
    document.body.dataset.page = page;
    updateStatus(status);
    setHeaderActions();
    if (page === "overview") await loadOverview(seq);
    else if (page === "chat") await loadChat(seq);
    else if (["config","persona","runtime","retrieval"].includes(page)) await loadConfig(page, seq);
    else if (["memories","memory-settings"].includes(page)) nextOffset = await renderMemories(seq, nextOffset);
    else if (page === "stickers") nextOffset = await renderStickers(seq, nextOffset);
    else if (Object.hasOwn(pluginPages, page)) await renderPlugins(seq, capabilityTarget);
    else if (page.startsWith("activity-")) await loadActivity();
    else nextOffset = await renderRecords(seq, nextOffset);
    if (seq !== navSeq) return;
    offset = nextOffset;
    $("#updated").textContent = "最近刷新 "+new Date().toLocaleTimeString("zh-CN",{hour12:false});
  } catch (error) {
    if (seq === navSeq) throw error;
  } finally {
    if (seq === navSeq) {
      $("#content").setAttribute("aria-busy","false");
      for (const control of document.querySelectorAll(".pager button[data-pending]")) {
        delete control.dataset.pending;
        control.disabled = false;
      }
    }
  }
}
async function navigate(capabilityTarget) {
  if (location.hash === "#main") {
    history.replaceState(null, "", "#" + page);
    $("#main").focus();
    if (activityNavLoaded) return;
  }
  if (!siteConfigLoaded) loadSiteConfig();
  const seq = activityNavLoaded ? navSeq : ++navSeq;
  if (!activityNavLoaded) {
    try { await loadActivityNavigation(false, seq); }
    catch (error) { if (seq === navSeq) throw error; }
    if (seq !== navSeq) return;
  }
  if (location.hash === "#plugins") history.replaceState(null, "", "#tools");
  if (location.hash === "#channels") {
    const legacy = Object.keys(activityPlugins).find(key => activityPlugins[key].page_id === "qq");
    history.replaceState(null, "", legacy ? "#" + legacy : "#activities");
  }
  const next = Object.hasOwn(pages, location.hash.slice(1)) ? location.hash.slice(1) : "overview";
  if (dirty && next === page) return;
  if (dirty) {
    const leave = await confirmDialog("离开当前页面", "配置尚未保存，确定离开？", "确认离开");
    if (seq !== navSeq) return;
    if (!leave) { history.replaceState(null,"","#"+page); return; }
  }
  notify("");
  dirty = false;
  page = next;
  if (page !== "stickers") { stickerCollection = "auto"; stickerCategory = ""; }
  if (page === "stickers" || activityPlugins[page]) $("#feature-group").open = true;
  offset = 0;
  $("#page-title").textContent = pages[page];
  $("#main").focus({preventScroll:true});
  window.scrollTo(0, 0);
  document.title = pages[page] + " · " + (siteConfig.site_title || "BuwuBot");
  for (const link of document.querySelectorAll("#sidebar nav a")) {
    if (link.dataset.page === (parentPage[page] || page)) link.setAttribute("aria-current","page");
    else link.removeAttribute("aria-current");
  }
  const canInstant = config && status && (instantPages.has(page) || page.startsWith("activity-"));
  if (!canInstant || Date.now() - coreLoadedAt >= 8000) {
    setHeaderActions();
    setContent(memoryViews.some(([id]) => id === page) && pageTabs(page, memoryViews),
      h("p", {class:"hint"}, "正在加载…"));
  }
  await refresh({force: false, capabilityTarget});
}
$(".skip").addEventListener("click", event => {
  event.preventDefault();
  $("#main").focus();
  $("#main").scrollIntoView();
});
$("#refresh").addEventListener("click",event=>run(async()=>{
  if(dirty && !await confirmDialog("放弃未保存的修改", "配置尚未保存，刷新会放弃修改。确定刷新？", "确认刷新"))return;
  dirty=false;$("#notice").hidden=true;
  $("#refresh").setAttribute("aria-busy","true");
  try { await refresh(); } finally { $("#refresh").removeAttribute("aria-busy"); }
},event.currentTarget));
$("#close-editor").addEventListener("click", () => dismiss($("#editor")));
$("#cancel-editor").addEventListener("click", () => dismiss($("#editor")));
window.addEventListener("hashchange",()=>run(navigate));
window.addEventListener("beforeunload",event=>{if(dirty){event.preventDefault();event.returnValue="";}});

const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
const narrow = window.matchMedia("(max-width: 800px)");
function setDrawer(open, restoreFocus = false) {
  document.body.dataset.drawer = open ? "open" : "closed";
  $("#open-nav").setAttribute("aria-expanded", String(open));
  $("#main").inert = open;
  $(".skip").inert = open;
  $("#sidebar").inert = narrow.matches && !open;
  if (open) $("#close-nav").focus();
  else if (restoreFocus) $("#open-nav").focus();
}
$("#open-nav").addEventListener("click", () => setDrawer(true));
for (const id of ["#scrim","#close-nav"]) $(id).addEventListener("click", () => setDrawer(false, true));
$("#sidebar").addEventListener("click", event => {
  if (narrow.matches && event.target.closest("a")) setDrawer(false, true);
});
window.addEventListener("keydown", event => {
  if (event.key === "Escape" && document.body.dataset.drawer === "open") setDrawer(false, true);
});
narrow.addEventListener("change", () => setDrawer(false));
setDrawer(false);
$("#collapse").addEventListener("click", () => {
  const compact = document.body.dataset.compact !== "true";
  document.body.dataset.compact = String(compact);
  $("#collapse").setAttribute("aria-expanded", String(!compact));
  $("#collapse").setAttribute("aria-label", compact ? "展开侧栏" : "收起侧栏");
});
const navIcons = {overview:"home", chat:"chat", config:"settings", memories:"memory",
  tools:"tool", capabilities:"cube", activities:"connect", "memory-settings":"layers", records:"file"};
for (const link of document.querySelectorAll("#sidebar [data-page]")) {
  const title = link.textContent;
  link.title = title;
  link.setAttribute("aria-label", title);
  link.replaceChildren(icon(navIcons[link.dataset.page]), h("span", {}, title));
}
for (const [id, name] of Object.entries({"#close-editor":"close", "#close-nav":"close",
    "#open-nav":"menu", "#collapse":"sidebar"})) $(id).append(icon(name));
$("#refresh").prepend(icon("refresh"));

// Keep the status visible without replacing an active editor or its revision.
window.setInterval(async () => {
  if (document.hidden || !status || $("#content").getAttribute("aria-busy") === "true") return;
  const seq = navSeq;
  try {
    const snapshot = await api("status");
    if (seq === navSeq) {
      status = snapshot;
      updateStatus(status);
    }
  } catch {
    if (seq === navSeq) $("#live-status").replaceChildren(statusDot("err"), "离线");
  }
}, 30000);
run(navigate);
