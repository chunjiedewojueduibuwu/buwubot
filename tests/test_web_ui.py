"""Exercise real view loaders with controllable responses and a small DOM stand-in."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest


def test_bundled_settings_use_short_labels():
    from buwubot.learning_activity import SETTINGS_SECTIONS
    from buwubot.qq_activity import QQ_SETTINGS_SECTIONS

    sections = [*QQ_SETTINGS_SECTIONS, *SETTINGS_SECTIONS]
    labels = [field["label"] for section in sections for field in section["fields"]]
    plugins = Path(__file__).parents[1] / "plugins"
    for folder in ("capabilities/vision", "capabilities/stickers", "capabilities/voice_tts",
                   "skills/bilibili_video",
                   "skills/dice", "skills/media_gen", "skills/web_search"):
        manifest = json.loads((plugins / folder / "plugin.json").read_text(encoding="utf-8"))
        labels.extend(field["label"] for field in manifest["settings"])
    assert {"视觉模型", "接口地址", "接口密钥", "每段时长", "最大并发", "默认骰面", "表情包上限"} <= set(labels)
    for label in labels:
        assert 2 <= len(label) <= 6 and not re.search(r"[（）()]", label), label


def run_web_ui_checks(checks):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for the vanilla JS regression test")
    script = Path(__file__).parents[1] / "src/buwubot/web/app.js"
    harness = r"""
const assert = require("node:assert/strict");
const nodes = new Map();
class Node {
  children = [];
  dataset = {};
  isConnected = true;
  prepend(...values) { this.children.unshift(...values); }
  scrollTo(options) { this.lastScroll = options; }
  scrollIntoView(options) { this.scrolledIntoView = options; }
  requestSubmit() { this.submit({preventDefault(){}}); }
  append(...values) {
    for (const child of values) if (child instanceof Node) child.parent = this;
    // Match the DOM's conversion of non-Node arguments, including null.
    this.children.push(...values.map(child => child instanceof Node ? child : String(child)));
  }
  *descendants() {
    for (const child of this.children) if (child instanceof Node) {
      yield child;
      yield* child.descendants();
    }
  }
  get elements() {
    const fields = [...this.descendants()].filter(node => node.name);
    for (const field of fields) fields[field.name] = field;
    return fields;
  }
  closest(selector) {
    return "." + this.className === selector ? this : this.parent.closest(selector);
  }
  querySelector(selector) {
    if (selector === '[type="submit"]') return [...this.descendants()].find(node => node.type === "submit");
    if (selector === ':is(input, textarea, select):enabled:not([type="hidden"])') {
      return [...this.descendants()].find(node =>
        ["input", "textarea", "select"].includes(node.localName) && !node.disabled && node.type !== "hidden");
    }
    return [...this.descendants()].find(node => node.className?.split(" ").includes(selector.slice(1)));
  }
  replaceChildren(...values) { this.children = []; this.append(...values); }
  replaceWith(node) {
    node.parent = this.parent;
    this.parent.children[this.parent.children.indexOf(this)] = node;
  }
  removeAttribute(key) { delete this[key]; }
  setAttribute(key, value) { this[key] = value; }
  getAttribute(key) { return this[key]; }
  addEventListener(key, handler) { this[key === "close" ? "onclose" : key] = handler; }
  showModal() { this.open = true; }
  close(value = "") {
    this.open = false;
    this.returnValue = value;
    setImmediate(() => this.onclose?.());
  }
  remove() { this.parent.children = this.parent.children.filter(child => child !== this); }
  focus() { this.focused = true; }
}
class FormData {}
class FileReader {
  readAsDataURL(file) { this.result = file.data; this.onload(); }
}
const memoryLink = new Node();
memoryLink.dataset.page = "memories";
const document = {
  body: new Node(),
  querySelector(key) {
    if (!nodes.has(key)) nodes.set(key, new Node());
    return nodes.get(key);
  },
  querySelectorAll: selector => selector === "#sidebar nav a" ? [memoryLink] : [],
  createElement: localName => Object.assign(new Node(), {localName}),
  createElementNS: () => new Node(),
  createDocumentFragment: () => new Node(),
};
const window = new Node();
window.matchMedia = () => new Node();
window.setInterval = handler => { window.poll = handler; };
const location = {hash:"#records"};
const history = {
  replaceState: (_, __, hash) => { location.hash = hash; },
  pushState: (_, __, hash) => { location.hash = hash; },
};
const response = data => ({ok:true, json:async () => data});
const settings = {group_ids:[], aliases:[], persona_name:"助手", active_poll_seconds:60};
let fetch = async url => response(url === "/api/config" ?
  {settings, memory_schema_version:2, revision:1} : {items:[], total:0});
"""
    subprocess.run([node, "-"], input=harness + script.read_text(encoding="utf-8") + checks,
                   encoding="utf-8", check=True, timeout=15)


def test_voice_preview_uses_saved_settings_and_releases_audio():
    manifest = Path(__file__).parents[1] / "plugins/capabilities/voice_tts/plugin.json"
    run_web_ui_checks("const tts = " + manifest.read_text(encoding="utf-8") + r""";
(async () => {
  const tick = () => new Promise(resolve => setImmediate(resolve));
  await tick();
  $("#edit-form").append(h("button", {type:"submit"}));
  const fields = $("#edit-fields");
  const editor = $("#editor");
  skillSettingsEditor({...tts, config:{}, enabled:false});
  assert.ok(!fields.querySelector(".voice-preview"));
  editor.close();
  await tick();
  skillSettingsEditor({...tts, config:{tts_mode:"fish"}, enabled:true, active:true});
  assert.equal(fields.elements.tts_mode.localName, "select");
  assert.equal(fields.elements.tts_mode.children.find(option => option.selected).value, "fish");
  assert.ok(fields.elements.tts_mode.children.some(option => option.value === "indextts2"));
  assert.equal(fields.elements.tts_format.children.length, 3);
  assert.equal(fields.elements.qq_voice_mode, undefined);
  assert.equal(fields.elements.tts_api_key.type, "password");
  fields.elements.tts_api_key.value = "unsaved";
  const area = fields.querySelector(".voice-preview");
  const find = tag => [...area.descendants()].find(node => node.localName === tag);
  const input = find("input"), play = find("button"), player = find("audio");
  const unload = [...area.descendants()].find(node => node.children.includes("释放显存"));
  assert.equal(unload.type, "button");
  assert.equal(input.value, "你好呀，语音试听正常。");
  assert.equal(input.maxLength, 200);
  assert.equal(play.type, "button");
  assert.ok(player.hidden && player.controls);
  input.value = "  早上好  ";
  const requests = [], revoked = [];
  let played = 0;
  URL.createObjectURL = blob => "blob:" + blob;
  URL.revokeObjectURL = url => revoked.push(url);
  player.play = async () => { played++; };
  player.pause = player.load = () => {};
  fetch = async (url, opts) => {
    requests.push([url, opts.method, JSON.parse(opts.body)]);
    if (requests.length === 1) return {ok:false, status:400, json:async () => ({detail:"请填写接口地址"})};
    return {ok:true, blob:async () => "audio" + requests.length};
  };
  await play.click({currentTarget:play});
  assert.equal(find("small").textContent, "请填写接口地址");
  assert.ok(!play.disabled && player.hidden);
  await play.click({currentTarget:play});
  assert.deepEqual(requests[1], ["/api/voice/preview", "POST", {text:"早上好"}]);
  assert.ok(!player.hidden && player.src === "blob:audio2" && played === 1);
  await play.click({currentTarget:play});
  assert.deepEqual(revoked, ["blob:audio2"]);
  fetch = async (url, opts) => {
    requests.push([url, opts.method, JSON.parse(opts.body)]);
    if (requests.length === 4) return {ok:false, status:403, json:async () => ({detail:"仅限本机"})};
    return response({message:"已接受释放显存请求"});
  };
  const pending = unload.click({currentTarget:unload});
  assert.ok(play.disabled && unload.disabled);
  await pending;
  assert.equal(find("small").textContent, "仅限本机");
  assert.ok(!play.disabled && !unload.disabled);
  await unload.click({currentTarget:unload});
  assert.deepEqual(requests.at(-1), ["/api/voice/unload", "POST", {}]);
  assert.equal(find("small").textContent, "已接受释放显存请求");
  editor.close();
  await tick();
  assert.deepEqual(revoked, ["blob:audio2", "blob:audio3"]);
})().catch(error => { console.error(error); process.exitCode = 1; });
""")


def test_qq_voice_setting_uses_activity_form():
    from buwubot.qq_activity import QQ_SETTINGS_SECTIONS

    field = next(f for section in QQ_SETTINGS_SECTIONS for f in section['fields']
                 if f['key'] == 'qq_voice_mode')
    run_web_ui_checks("const voiceSetting = " + json.dumps(field) + r""";
(async () => {
  await new Promise(resolve => setImmediate(resolve));
  config.settings.qq_voice_mode = "on_request";
  const qq = {id:"qq", settings_sections:[{title:"消息回复", fields:[voiceSetting]}],
    optional_capabilities:[{name:"audio.synthesize", version:1, available:false, providers:[]}]};
  const form = activitySettingsForm(qq);
  const strategy = form.elements.qq_voice_mode;
  assert.equal(strategy.localName, "select");
  assert.deepEqual(strategy.children.map(option => option.value), ["off", "on_request", "auto"]);
  assert.equal(strategy.children.find(option => option.selected).value, "on_request");
  const hint = strategy.closest(".field").querySelector(".capability-hint");
  assert.ok(hint.querySelector(".warning").children.includes(
    "需安装并启用「语音合成」能力插件（当前未就绪，发语音将自动回落文字）"));
  const jump = hint.children.find(n => n.children.includes("前往能力插件"));
  assert.equal(jump.type, "button");
  qq.optional_capabilities[0] = {...qq.optional_capabilities[0], available:true, providers:["skill:voice"]};
  const ready = activitySettingsForm(qq).elements.qq_voice_mode.closest(".field");
  const labels = [...ready.descendants()].flatMap(n => n.children).filter(v => typeof v === "string");
  assert.ok(labels.includes("已连接语音合成能力"));
  assert.doesNotMatch(labels.join(""), /安装并启用|前往能力插件/);
  const legacy = activitySettingsForm({...qq, optional_capabilities:[]});
  assert.ok(!legacy.querySelector(".capability-hint"));
  assert.ok([...legacy.descendants()].some(n => n.children.includes("需启用「语音合成」能力插件。")));
  const changes = [];
  fetch = async (url, opts) => {
    changes.push([url, opts.method, JSON.parse(opts.body).changes]);
    return response(config);
  };
  strategy.value = "auto";
  form.isConnected = false;
  await form.submit({preventDefault(){}});
  assert.deepEqual(changes, [["/api/plugins/qq/settings", "PATCH", {qq_voice_mode:"auto"}]]);
  fetch = async () => response({items:[]});
  await jump.click({currentTarget:jump});
  assert.equal(location.hash, "#capabilities");
  assert.equal(page, "capabilities");
  assert.ok($("#content").querySelector(".install").focused);
})().catch(error => { console.error(error); process.exitCode = 1; });
""")


def test_optional_capability_hints_in_tool_and_sticker_settings():
    plugins = Path(__file__).parents[1] / "plugins"
    manifests = [
        json.loads((plugins / folder / "plugin.json").read_text(encoding="utf-8"))
        for folder in ("skills/bilibili_video", "capabilities/stickers")
    ]
    run_web_ui_checks("const [video, stickers] = " + json.dumps(manifests) + r""";
(async () => {
  await new Promise(resolve => setImmediate(resolve));
  const labels = node => [...node.descendants()].flatMap(n => n.children)
    .filter(v => typeof v === "string").join(" ");
  const jump = node => [...node.descendants()].find(n => n.children.includes("前往能力插件"));
  $("#edit-form").append(h("button", {type:"submit"}));
  for (const cap of video.optional_capabilities) cap.available = cap.name === "audio.transcribe";
  skillSettingsEditor({...video, config:{}});
  const fields = $("#edit-fields").elements;
  assert.match(labels(fields.allow_audio.closest(".field")), /已连接语音识别能力/);
  assert.ok(!jump(fields.allow_audio.closest(".field")));
  const frames = fields.allow_frames.closest(".field");
  assert.match(labels(frames), /需安装并启用「视觉理解」能力插件/);
  const provider = version => ({kind:"capability", installed:true, enabled:false, id:"provider" + version,
    provides:[{name:"vision.understand", version}]});
  fetch = async () => response({items:[provider(2), provider(1)]});
  assert.ok($("#editor").open);
  await jump(frames).click({currentTarget:jump(frames)});
  assert.ok(!$("#editor").open);
  assert.equal(location.hash, "#capabilities");
  const cards = $("#content").querySelector(".plugin-list").children;
  assert.ok(!cards[0].focused && cards[1].focused && cards[1].scrolledIntoView);

  const library = {...stickers, config:{}};
  library.optional_capabilities[0].available = false;
  const form = stickerSettingsForm(library);
  assert.match(labels(form), /自动识图入库需安装并启用「视觉理解」能力插件/);
  assert.equal(jump(form).type, "button");
  library.optional_capabilities[0].available = true;
  const ready = stickerSettingsForm(library);
  assert.match(labels(ready), /已连接视觉理解能力/);
  assert.ok(!jump(ready));

  const other = {...video, id:"other", config:{}, optional_capabilities:[
    {name:"audio.transcribe", version:1, available:false},
    {name:"message.private.send", version:1, available:false},
  ]};
  const fieldsOnly = panel(skillSettingsFields(other));
  assert.match(labels(fieldsOnly), /需安装并启用「语音识别」能力插件/);
  assert.doesNotMatch(labels(fieldsOnly), /message\.private\.send/);
})().catch(error => { console.error(error); process.exitCode = 1; });
""")


def test_chat_voice_button_load_pause_replay_and_dispose():
    run_web_ui_checks(r"""
(async () => {
  await new Promise(resolve => setImmediate(resolve));
  page = "chat";
  const items = [
    {id:"web:1", role:"user", text:"你好", can_voice:true},
    {id:"outgoing:1", role:"assistant", text:"你好呀", can_voice:true},
    {id:"outgoing:2", role:"assistant", text:"没有语音"}
  ];
  let calls = 0, revoked;
  URL.createObjectURL = () => "blob:reply";
  URL.revokeObjectURL = url => { revoked = url; };
  fetch = async (url, opts) => {
    if (url === "/api/chat/messages") return response({items, can_send:true});
    assert.equal(url, "/api/chat/messages/outgoing%3A1/voice");
    assert.equal(opts.method, "POST");
    assert.deepEqual(JSON.parse(opts.body), {});
    if (++calls === 1) return {ok:false, status:502, json:async () => ({detail:"合成失败"})};
    return {ok:true, blob:async () => "ok"};
  };
  await refresh({viewOnly:true});
  const rows = $("#content").querySelector(".chat-log").children;
  assert.deepEqual(rows.map(row => !!row.querySelector(".chat-voice")), [false, true, false]);
  assert.equal(rows[1].querySelector(".bubble").children[0], "你好呀");
  const voice = rows[1].querySelector(".chat-voice");
  const [toggle, audio, status] = voice.children;
  assert.ok(toggle.children.includes("语音播放"));
  assert.equal(audio.localName, "audio");
  assert.ok(audio.hidden && audio.controls);
  const playEvent = audio.play, pauseEvent = audio.pause;
  audio.play = async () => { audio.paused = false; playEvent(); };
  audio.pause = () => { audio.paused = true; pauseEvent(); };
  audio.load = () => {};
  const click = () => toggle.click({currentTarget:toggle});
  const pending = click();
  assert.ok(toggle.disabled && toggle.textContent === "正在合成…");
  await pending;
  assert.equal(status.textContent, "合成失败");
  assert.ok(!toggle.disabled && audio.hidden);
  await click();
  assert.ok(!audio.hidden && audio.src === "blob:reply" && !audio.paused);
  assert.equal(toggle.textContent, "暂停播放");
  await click();
  assert.ok(audio.paused && toggle.textContent === "语音播放");
  await click();
  assert.ok(!audio.paused && calls === 2);
  delete items[1].can_voice;
  await refresh({viewOnly:true});
  assert.ok(audio.paused && revoked === "blob:reply");
  assert.ok(!$("#content").querySelector(".chat-voice"));
})().catch(error => { console.error(error); process.exitCode = 1; });
""")


def test_stickers_omit_null_import_reason():
    run_web_ui_checks(r"""
(async () => {
  await new Promise(resolve => setImmediate(resolve));
  page = "stickers";
  const content = $("#content");
  const text = node => node instanceof Node ? node.children.map(text).join("") : node;
  assert.equal(text(h("div", {}, [false, null, [undefined, 0]])), "0");
  for (const collection of ["curated", "auto"]) {
    stickerCollection = collection;
    for (const can_import of [true, false]) {
      for (const import_reason of [null, undefined, false]) {
        fetch = async () => response({items:[], total:0, can_import, import_reason});
        await renderStickers(navSeq, 0);
        assert.match(text(content), /自动收集精选库设置/);
        assert.doesNotMatch(text(content), /null|undefined|false/);
        assert.ok(!content.querySelector(".warning"));
        if (collection === "curated") {
          const button = [...content.descendants()].find(n => n.children.includes("导入"));
          assert.equal(button.title, "");
          assert.equal(button.disabled, !can_import);
        }
      }
    }
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
""")


def test_async_views_and_conversation_isolation():
    checks = r"""
(async () => {
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(page, "records");
  assert.equal($("#feature-nav").children.length, 0);
  assert.ok(!$("#feature-group").open);
  assert.ok(!Object.hasOwn(pages, "stickers"));
  const initialFetch = fetch;
  const tick = () => new Promise(resolve => setImmediate(resolve));
  const nodesInView = () => [...$("#content").descendants()];
  const control = text => nodesInView().find(node => node.children.includes(text));
  narrow.matches = true;
  $("#open-nav").click();
  assert.ok($("#main").inert && !$("#sidebar").inert && $("#close-nav").focused);
  window.keydown({key:"Escape"});
  assert.ok(!$("#main").inert && $("#sidebar").inert && $("#open-nav").focused);
  narrow.matches = false;
  narrow.change();
  $("#collapse").click();
  assert.equal($("#collapse")["aria-expanded"], "false");
  $("#collapse").click();
  assert.equal($("#collapse")["aria-expanded"], "true");
  const activity = {id:"qq", page_id:"qq", name:"QQ 聊天", kind:"activity", installed:false};
  fetch = async url => response({items:["/api/plugins","/api/activity-plugins"].includes(url) ? [activity] : []});
  await loadActivityNavigation(true);
  assert.equal($("#feature-nav").children.length, 0);
  assert.ok(!Object.hasOwn(pages, "activity-qq"));
  assert.equal($("#feature-group").hidden, true);
  await loadOverview(navSeq);
  const overview = [...$("#content").descendants()];
  assert.ok(overview.some(node => node.href === "#chat"));
  assert.ok(!overview.some(node => node.href === "#activity-qq" || node.children.includes("QQ 聊天")));
  const visibleLabels = () => [...$("#content").descendants()].flatMap(node =>
    node.children.filter(value => typeof value === "string"));
  assert.ok(overview.some(n => n.href === "#config"));
  status.configured = true;
  status.mode = "active";
  await loadOverview(navSeq);
  assert.ok(control("开始聊天") && control("运行心跳") && control("记忆检索"));
  for (const [view, expected] of [["config", "模型连接"], ["persona", "当前人格"],
      ["runtime", "每日作息"], ["memory-settings", "关联检索与保留"], ["retrieval","语义检索"],
      ["tools","暂无工具插件"], ["capabilities","暂无能力插件"], ["activities","暂无活动插件"]]) {
    page = view;
    await refresh({viewOnly:true});
    assert.ok(visibleLabels().includes(expected), view);
    assert.ok(!visibleLabels().some(label => label.includes("QQ")));
    assert.ok(!$("#content").elements.some(n => /^(qq_|owner_|group_|private_|snowluma_|learning_|sticker_)/.test(n.name)));
    if (!["tools","capabilities","activities"].includes(view)) {
      assert.ok($("#header-extra").children.at(-1).children.includes("保存"));
    }
    const fields = $("#content").elements;
    for (const label of nodesInView().filter(n => n.localName === "label")) {
      const title = label.children.find(value => typeof value === "string");
      assert.match(title, /^[^（）()]{2,6}$/);
    }
    if (view === "config") {
      assert.ok(control("接口地址") && control("接口密钥") && control("请求超时"));
      assert.match(fields.chat_gateway_model.placeholder, /逗号/);
      assert.equal(fields.model_timeout_seconds.placeholder, "5–600");
      assert.ok(fields.model_timeout_seconds.parent.children[1].children.includes("秒"));
    }
    if (view === "runtime") {
      assert.equal(fields.bedtime.type, "time");
      assert.ok(fields.retention_days.parent.children[1].children.includes("天"));
    }
  }
  assert.ok($("#live-status").children.includes("运行中"));
  config.settings.memory_policies = {recent:{strategy:"recency", half_life_minutes:30, forget_threshold:0.01,
    reinforcement_gain:0.15, merge_recall_gain:0.05, distilled_secondary_days:14, distilled_important_days:30}};
  config.memory_dynamics_defaults = {minimum_half_life:60};
  renderMemorySettings(true, ["recent"]);
  assert.ok(control("基准半衰期") && control("遗忘阈值") && control("提炼后原记忆的半衰期"));
  assert.equal($("#content").elements.forget_recent.value, 1);
  const parameters = nodesInView().filter(n => n["data-dynamics-layer"] === "recent");
  assert.equal(new Set(parameters.map(n => n["data-key"])).size, 22);
  const minimum = parameters.find(n => n["data-key"] === "minimum_half_life");
  assert.equal(minimum.value, 60);
  assert.ok(minimum.parent.children[1].children.includes("秒"));
  renderMemorySettings(false, ["recent"]);
  assert.ok(control("提炼为次要") && control("提炼为重要") && !control("遗忘曲线"));
  delete config.settings.memory_policies;
  delete config.memory_dynamics_defaults;
  for (const [view, resource] of [["activities","activity-plugins"],["tools","skill-plugins"],["capabilities","skill-plugins"]]) {
    page = view;
    const uploads = [];
    fetch = async (url, options) => {
      if (options?.method === "POST") uploads.push([url,options.headers["Content-Type"],options.body.name]);
      return initialFetch(url);
    };
    await refresh({viewOnly:true});
    const install = $("#content").querySelector(".install");
    const upload = install.elements.package;
    const submitter = install.querySelector('[type="submit"]');
    upload.files = [{name:"oversize.zip", size:8*1024*1024+1}];
    install.submit({preventDefault(){},submitter});
    await tick();
    assert.equal(uploads.length, 0);
    assert.ok(!$("#notice").hidden);
    upload.files = [{name:"example.zip", size:500}];
    install.submit({preventDefault(){},submitter});
    await tick();
    assert.deepEqual(uploads, [["/api/"+resource+"/install","application/zip","example.zip"]]);
  }

  const blocked = pluginCard({...activity, installed:true, enabled:false, key:"activity:qq",
    requires:[{key:"skill:base", version:">=1", available:false}],
    optional_requires:[{key:"skill:extra", available:true}],
    provides:[{name:"example.reply", version:2}],
    optional_capabilities:[{name:"audio.synthesize", version:1, available:true, providers:["skill:voice"]}],
    can_enable:false, blocked_by:[{key:"skill:base", reason:"disabled"}],
    required_by:["skill:client"], can_uninstall:false});
  const controls = [...blocked.descendants()];
  const messages = controls.flatMap(n => n.children).filter(s => typeof s === "string").join(" ");
  assert.match(messages, /受阻/);
  assert.doesNotMatch(messages, /skill:extra|audio.synthesize|example.reply/);
  assert.match(messages, /skill:base/);
  assert.ok(!blocked.querySelector(".dependency-pill"));
  assert.match(messages, /请先卸载 skill:client/);
  const cardSettings = item => [...pluginCard(item).descendants()].find(n => n.children.includes("设置"));
  const cardActions = card => card.querySelector(".item-actions").children.map(n => n.children[0]);
  assert.deepEqual(cardActions(blocked), ["启用","卸载"]);
  assert.ok(!controls.some(n => n.href === "#activity-qq"));
  assert.ok(controls.some(n => n.disabled && n.title.includes("skill:base")));
  assert.ok(controls.some(n => n.disabled && n.title.includes("skill:client")));
  const provider = pluginCard({...activity, installed:true, enabled:true, active:true,
    enabled_dependents:["skill:child"], can_disable:false});
  assert.deepEqual(cardActions(provider), ["停用","卸载"]);
  assert.ok([...provider.descendants()].some(n => n.disabled && n.title.includes("skill:child")));
  assert.equal(pluginStatus({active:true, enabled:true}), "运行中");
  assert.equal(pluginStatus({active:false, enabled:true}), "已启用");
  assert.equal(pluginStatus({enabled:false}), "已停用");
  const skill = {id:"demo", kind:"skill", enabled:false, installed:true, revision:4};
  const writes = [];
  fetch = async (url, options) => {
    if (options?.method === "PATCH") writes.push([url, JSON.parse(options.body)]);
    return initialFetch(url);
  };
  const enable = [...pluginCard(skill).descendants()].find(n => n.children.includes("启用"));
  await enable.click({currentTarget:enable});
  assert.deepEqual(writes, [["/api/skill-plugins/demo/enabled", {revision:4, enabled:true}]]);
  const capability = {...skill, id:"sense", kind:"capability", hooks:{"reply.context":"context"}};
  const capToggle = [...pluginCard(capability).descendants()].find(n => n.children.includes("启用"));
  await capToggle.click({currentTarget:capToggle});
  assert.equal(writes[1][0], "/api/skill-plugins/sense/enabled");
  location.hash = "#plugins";
  await navigate();
  assert.equal(location.hash, "#tools");
  fetch = async () => response({items:[skill, capability, {...activity, installed:true}]});
  for (const [view, type] of [["tools","tool"], ["capabilities","capability"], ["activities","activity"]]) {
    page = view;
    await refresh({viewOnly:true});
    const badges = nodesInView().filter(n => n["data-plugin-type"]);
    assert.deepEqual(badges.map(n => n["data-plugin-type"]), [type]);
    assert.ok(!visibleLabels().some(label => /^(工具|能力|活动)插件$|reply.context/.test(label)));
    assert.ok(!$("#content").querySelector(".plugin-group"));
  }
  for (const [plugin_type, label] of [["tool","工具"], ["capability","能力"], ["activity","活动"]]) {
    const card = pluginCard({...skill, plugin_type, page_id:"demo", background:true, status_message:null});
    const badge = card.querySelector(".plugin-type");
    assert.equal(badge["data-plugin-type"], plugin_type);
    assert.ok(badge.children.includes(label));
    assert.ok(!card.querySelector(".hint"));
  }
  assert.equal(pluginCard(skill).querySelector(".plugin-type")["data-plugin-type"], "tool");

  page = "chat";
  const transcript = [];
  fetch = async (url, options) => {
    assert.equal(url, "/api/chat/messages");
    if (options.method === "POST") {
      assert.deepEqual(JSON.parse(options.body), {text:"<hello>"});
      transcript.push({role:"user", text:"<hello>", status:"received", time:1},
                      {role:"assistant", text:"收到", sticker_id:"a".repeat(64), status:"sent", time:2});
      return response({id:"web:1", status:"pending"});
    }
    return response({items:transcript, can_send:true});
  };
  await refresh({viewOnly:true});
  const compose = $("#content").querySelector(".chat-compose");
  const draft = compose.children[0];
  const send = compose.querySelector('[type="submit"]');
  assert.equal(send.disabled, false);
  draft.value = " <hello> ";
  draft.input({target:draft});
  for (const modifier of [{shiftKey:true}, {isComposing:true}, {keyCode:229}]) {
    draft.keydown({key:"Enter", ...modifier, preventDefault(){assert.fail("unexpected submit");}});
  }
  assert.equal(transcript.length, 0);
  draft.keydown({key:"Enter", preventDefault(){}});
  assert.ok(send.disabled && draft.readOnly);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(draft.value, "");
  const log = $("#content").querySelector(".chat-log");
  assert.deepEqual(log.children.map(node => node.querySelector(".bubble").children[0]), ["<hello>", "收到"]);
  assert.equal(log.lastScroll.behavior, "smooth");
  assert.equal($("#content").querySelector(".chat-sticker").src, "/api/media/" + "a".repeat(64));
  assert.equal(chatDraft, "");
  const thumb = $("#content").querySelector(".thumbnail");
  thumb.click();
  const lightbox = document.body.children.at(-1);
  assert.ok(lightbox.open);
  assert.equal(lightbox.children[0].src, "/api/media/" + "a".repeat(64));
  lightbox.close();
  await tick();
  const firstBubble = log.children[0];
  const next = [...transcript, {role:"user", status:"running", text:"等待"}];
  next[1] = {...next[1], text:"已收到"};
  fetch = async (_, options) => options.method === "POST"
    ? response({status:"pending"}) : response({items:next, can_send:true});
  draft.value = "等待";
  draft.input({target:draft});
  compose.requestSubmit();
  await tick();
  assert.equal(log.children[0], firstBubble);
  assert.equal(log.children[1].querySelector(".bubble").children[0], "已收到");
  assert.equal(log.children.length, 3);
  assert.ok($("#content").querySelector(".typing"));
  fetch = async (_, options) => options.method === "POST"
    ? {ok:false, status:409, json:async () => ({detail:"暂停发送"})}
    : response({items:next, can_send:true});
  draft.value = "保留草稿";
  draft.input({target:draft});
  compose.requestSubmit();
  await tick();
  assert.equal(chatDraft, "保留草稿");
  assert.equal($("#notice").textContent, "暂停发送");
  fetch = async () => response({items:transcript, can_send:false});
  await refresh({viewOnly:true});
  assert.equal($("#content").querySelector(".chat-compose").children[0].value, "保留草稿");
  assert.equal($("#content").querySelector(".chat-compose").querySelector('[type="submit"]').disabled, true);

  const generic = {...activity, id:"demo", page_id:"demo", installed:true, name:"Demo",
    enabled_setting:"demo_enabled", enabled:false, can_enable:false,
    blocked_by:[{key:"skill:base",reason:"missing"}],
    settings_sections:[{title:"Settings", fields:[
      {key:"demo_enabled",type:"checkbox",label:"启用插件"},
      {key:"demo_interval", type:"number", label:"间隔"}
    ]}]};
  const changes = [];
  fetch = async (url, options) => {
    if (url === "/api/plugins") return response({items:[generic]});
    if (options?.method === "PATCH") {
      changes.push([url,JSON.parse(options.body)]);
      return response(config);
    }
    return initialFetch(url);
  };
  await loadActivityNavigation(true);
  page = "activity-demo";
  await refresh({viewOnly:true});
  const noActivityBreadcrumb = () => {
    assert.ok(!control("活动插件") && !nodesInView().some(n => n.href === "#activities"));
  };
  noActivityBreadcrumb();
  const save = $("#header-extra").children[0];
  assert.equal(save.type, "submit");
  assert.equal(save.form, "page-form");
  const activityForm = nodesInView().find(n => n.id === save.form);
  assert.ok(activityForm.elements.demo_enabled.disabled);
  assert.ok(visibleLabels().some(label => label.includes("skill:base")));
  assert.equal($("#feature-nav").children.length, 1);
  activityForm.elements.demo_interval.value = "45";
  activityForm.input();
  activityForm.submit({preventDefault(){}, submitter:save});
  await tick();
  assert.deepEqual(changes, [["/api/plugins/demo/settings", {
    revision:1, changes:{demo_interval:45}, confirm_evictions:false, eviction_preview:null
  }]]);
  assert.equal(dirty, false);
  const learning = {...activity, id:"learning", page_id:"learning", installed:true, name:"自主学习",
    background:true, status_message:"等待学习来源", enabled_setting:"learning_enabled", enabled:false,
    settings_sections:[{title:"学习安排", fields:[
      {key:"learning_enabled", type:"checkbox", label:"自主学习"},
      {key:"learning_sources", type:"textarea", label:"资料地址", placeholder:"每行一个公开 HTTPS 地址"},
      {key:"learning_segment_seconds", type:"number", label:"每段时长", bounds:[10,300]}
    ]}]};
  fetch = async url => url === "/api/plugins"
    ? response({items:[{...activity, installed:true}, learning, generic]}) : initialFetch(url);
  await loadActivityNavigation(true);
  const group = $("#feature-group");
  assert.equal(group.hidden, false);
  assert.ok(!group.open);
  assert.ok(!cardSettings(learning));
  const links = $("#feature-nav").children;
  assert.deepEqual(links.map(link => link.href), ["#activity-qq", "#activity-learning", "#activity-demo"]);
  const paths = links.map(link => link.children[0].children[0].d);
  assert.equal(new Set(paths).size, 3);
  assert.ok(!paths.includes(icon("connect").children[0].d));
  group.open = false;
  await loadActivityNavigation(true);
  assert.equal(group.open, false);
  location.hash = "#activity-qq";
  await navigate();
  assert.ok(group.open);
  noActivityBreadcrumb();
  group.open = false;
  location.hash = "#activity-demo";
  await navigate();
  assert.ok(group.open);
  assert.equal($("#page-title").textContent, "Demo");

  Object.assign(config.settings, {learning_sources:[], learning_segment_seconds:60, learning_enabled:false});
  fetch = async (url, options) => {
    if (url === "/api/plugins") return response({items:[learning]});
    if (options?.method === "PATCH") {
      changes.push([url,JSON.parse(options.body)]);
      return response(config);
    }
    return initialFetch(url);
  };
  await loadActivityNavigation(true);
  page = "activity-learning";
  await refresh({viewOnly:true});
  noActivityBreadcrumb();
  assert.ok(visibleLabels().includes("等待学习来源") && !visibleLabels().includes("未连接"));
  const learningForm = nodesInView().find(n => n.id === "page-form");
  assert.equal(learningForm.elements.learning_segment_seconds.max, 300);
  assert.equal(learningForm.elements.learning_segment_seconds.placeholder, "10–300");
  assert.match(learningForm.elements.learning_sources.placeholder, /HTTPS/);
  learningForm.elements.learning_enabled.checked = true;
  learningForm.elements.learning_sources.value = "https://example.org/a,b\nhttps://example.org/c";
  learningForm.input();
  learningForm.submit({preventDefault(){}, submitter:$("#header-extra").children[0]});
  await tick();
  assert.deepEqual(changes.at(-1), ["/api/plugins/learning/settings", {
    revision:1, changes:{learning_enabled:true,learning_sources:["https://example.org/a,b","https://example.org/c"]},
    confirm_evictions:false, eviction_preview:null
  }]);
  fetch = initialFetch;
  await loadActivityNavigation(true);
  assert.ok(!Object.hasOwn(pages, "activity-demo"));
  assert.ok(!Object.hasOwn(pages, "activity-learning"));
  assert.equal($("#feature-nav").children.length, 0);
  assert.ok(group.hidden);

  location.hash = "#members";
  await navigate();
  assert.equal($("#page-title").textContent, "记忆");
  assert.equal(memoryLink["aria-current"], "page");
  assert.equal(control("成员称呼")["aria-current"], "page");
  assert.ok(control("用户标识"));
  assert.equal(control("记忆条目").href, "#memories");
  location.hash = control("记忆条目").href;
  await navigate();
  assert.equal(control("记忆条目")["aria-current"], "page");
  assert.equal(control("成员称呼").href, "#members");
  assert.ok(!control("成员称呼")["aria-current"]);
  assert.ok(memoryLink["aria-current"] && control("筛选"));
  page = "records";
  const urls = [];
  fetch = async url => {
    urls.push(url);
    return response(url === "/api/mood" ? {valence:0,intensity:0} : {items:[],total:52});
  };
  scopes.memories = "knowledge:public";
  await api("memories");
  for (const resource of ["stickers","sticker-categories","members","messages"]) await api(resource);
  assert.match(urls.shift(), /conversation_id=knowledge%3Apublic/);
  assert.ok(urls.every(url => url.endsWith("conversation_id=all")));
  urls.length = 0;
  page = "memories";
  showMood = true;
  await loadMemories();
  assert.deepEqual(urls, ["/api/mood"]);
  showMood = false;
  urls.length = 0;
  await loadMemories();
  const search = $("#content").querySelector(".filter-bar");
  search.elements.query.value = "测试";
  search.elements.tier.value = "core";
  search.submit({preventDefault(){}});
  await tick();
  const query = new URL(urls.at(-1), "http://localhost").searchParams;
  assert.equal(query.get("tier"), "core");
  assert.equal(query.get("query"), "测试");
  assert.equal(query.get("conversation_id"), "knowledge:public");
  assert.ok(control("新增"));
  memoryQuery = memoryTier = "";

  page = "records";
  let release;
  const fast = fetch;
  fetch = () => new Promise(resolve => { release = resolve; });
  const slow = refresh({viewOnly:true, nextOffset:50});
  fetch = fast;
  page = "members";
  await loadRecords();
  assert.ok(visibleLabels().includes("用户标识"));
  assert.ok(!visibleLabels().some(label => label.includes("QQ")));
  const rendered = $("#content").children;
  release(response({items:[],total:100}));
  await slow;
  assert.equal($("#content").children, rendered);
  assert.equal(offset, 0);
  fetch = async () => { throw Error("offline"); };
  await assert.rejects(refresh({viewOnly:true, nextOffset:50}), /offline/);
  assert.equal(offset, 0);
  assert.equal($("#content").getAttribute("aria-busy"), "false");

  const library = {kind:"capability", id:"stickers", name:"表情包库", installed:true, enabled:true, active:true,
    revision:2, config:{sticker_total:75, sticker_per_category:20}, settings:[
      {name:"sticker_total", label:"表情包上限", type:"integer", default:200},
      {name:"sticker_per_category", label:"每类上限", type:"integer", default:20}],
    provides:[{name:"reply.stickers", version:1}]};
  fetch = async () => response({items:[library, {...activity, installed:true}]});
  await loadActivityNavigation(true);
  assert.equal($("#feature-nav").children[0].href, "#stickers");
  assert.equal(pages.stickers, "表情包");
  assert.equal($("#feature-nav").children[1].href, "#activity-qq");
  assert.equal(group.hidden, false);
  assert.deepEqual(cardActions(pluginCard(library)), ["停用","卸载"]);
  assert.ok(!cardSettings({...library, enabled:false, active:false}));
  group.open = false;
  location.hash = "#stickers";
  const importControl = () => control("导入");
  const uploaded = [];
  fetch = async (url, options) => {
    if (url === "/api/config" || url === "/api/status") return initialFetch(url);
    if (options.method === "POST") {
      uploaded.push([url, JSON.parse(options.body)]);
      return response({item:{bot_id:"local"}});
    }
    return response({items:[], total:0, can_import:true, import_reason:""});
  };
  await navigate();
  assert.equal(page, "stickers");
  assert.ok(group.open);
  const stickerTabs = () => $("#content").querySelector(".record-tabs").children;
  assert.deepEqual(stickerTabs().map(tab => tab.children[0]), ["自动收集", "精选库", "设置"]);
  assert.equal(stickerTabs()[0]["aria-pressed"], "true");
  assert.equal(stickerCollection, "auto");
  assert.ok(!importControl());
  const settingsTab = stickerTabs()[2];
  await settingsTab.click({currentTarget:settingsTab});
  assert.equal($("#content").elements.sticker_total.value, 75);
  assert.ok(!$("#editor").open);
  const curatedTab = stickerTabs()[1];
  await curatedTab.click({currentTarget:curatedTab});
  assert.equal(importControl().disabled, false);
  assert.equal(importControl().title, "");
  const picker = [...$("#content").descendants()].find(n => n.type === "file");
  picker.files = [{name:"cat.png", data:"data:image/png;base64,Y2F0"}];
  await picker.change();
  assert.deepEqual(uploaded, [["/api/stickers/import?conversation_id=all",
    {filename:"cat.png", content_base64:"data:image/png;base64,Y2F0"}]]);
  assert.equal(picker.value, "");
  stickerCategory = "removed";
  const requests = [];
  fetch = async url => {
    if (url.startsWith("/api/sticker-categories?")) return response({items:[{name:"kept",count:51}]});
    const params = new URL(url, "http://localhost").searchParams;
    const category = params.get("category");
    const start = Number(params.get("offset"));
    requests.push([category, start]);
    const total = category === "removed" ? 0 : 51;
    const items = start >= total ? [] : [{category:"kept", collection:"curated", collected_at:1}];
    const can_import = category === "kept";
    return response({items, total, can_import, import_reason:can_import ? "" : "尚未确认 QQ 账号，请登录后重试"});
  };
  await refresh({viewOnly:true, nextOffset:50});
  assert.deepEqual(requests.splice(0), [["removed", 50], [null, 0]]);
  assert.equal(stickerCategory, "");
  assert.equal(offset, 0);
  assert.ok($("#content").querySelector(".sticker-grid"));
  assert.equal(importControl().disabled, true);
  assert.equal(importControl().title, "尚未确认 QQ 账号，请登录后重试");
  assert.ok([...$("#content").descendants()].some(n => n.children.includes(importControl().title)));
  const guarded = nodesInView().find(n => n.type === "file");
  guarded.files = picker.files;
  await guarded.change();
  assert.equal(requests.length, 0);
  stickerCategory = "kept";
  await refresh({viewOnly:true, nextOffset:100});
  assert.deepEqual(requests, [["kept", 100], ["kept", 50]]);
  assert.equal(offset, 50);
  assert.equal(stickerCategory, "kept");
  assert.ok($("#content").querySelector(".sticker-grid"));
  assert.equal(importControl().disabled, false);

  const patches = [];
  fetch = async (url, options) => {
    if (url === "/api/plugins") return response({items:[library]});
    assert.ok(!url.startsWith("/api/stickers?") && !url.startsWith("/api/sticker-categories?"));
    if (options?.method !== "PATCH") return initialFetch(url);
    assert.equal(url, "/api/skill-plugins/stickers/settings");
    const body = JSON.parse(options.body);
    patches.push(body);
    if (!body.confirm_evictions) return {ok:false, status:409, json:async () =>
      ({detail:{eviction_count:1, eviction_preview:"preview"}})};
    library.revision++;
    Object.assign(library.config, body.changes);
    return response(library);
  };
  const settingsButton = stickerTabs()[2];
  await settingsButton.click({currentTarget:settingsButton});
  assert.equal(stickerTabs()[2]["aria-pressed"], "true");
  const editor = $("#editor"), submitter = $("#header-extra").children[0];
  const form = nodesInView().find(node => node.id === submitter.form);
  assert.ok(!editor.open && form);
  const capacities = form.elements;
  assert.ok(control("表情包上限") && control("每类上限"));
  assert.equal(capacities.sticker_total.value, 75);
  assert.equal(capacities.sticker_per_category.value, 20);
  assert.equal(capacities.sticker_total.max, 10000);
  assert.equal(capacities.sticker_per_category.max, 2000);
  capacities.sticker_total.value = "1";
  form.input();
  for (const confirm of [false, true]) {
    const saving = form.submit({preventDefault(){}, currentTarget:form, submitter});
    await tick();
    const dialog = document.body.children.at(-1);
    assert.ok(!editor.open && submitter.disabled && dialog.open);
    const submit = dialog.querySelector('[type="submit"]');
    assert.equal(dialog.children[0].method, "dialog");
    assert.ok(!submit.disabled);
    if (confirm) dialog.children[0].submit({preventDefault(){}, submitter:submit});
    else submit.parent.children[0].click();
    await saving;
    assert.equal(dirty, !confirm);
    assert.equal(submitter.disabled, false);
    assert.equal(document.body.children.length, 0);
  }
  assert.deepEqual(patches.map(p => !!p.confirm_evictions), [false, false, true]);
  assert.deepEqual(patches[0], {revision:2, changes:{sticker_total:1}});
  assert.equal(patches.at(-1).eviction_preview, "preview");
  assert.equal($("#content").elements.sticker_total.value, 1);
  library.active = false;
  await refresh();
  assert.equal($("#feature-nav").children.length, 0);
  assert.ok($("#content").elements.sticker_total);
  assert.ok(!$("#content").querySelector(".record-tabs"));
  fetch = async () => response({items:[]});
  await loadActivityNavigation(true);
  assert.ok(!Object.hasOwn(pages, "stickers"));

  $("#edit-form").append(h("button", {type:"submit"}));
  const vision = {kind:"capability", id:"vision", name:"视觉理解", config:{},
    settings:[{name:"vision_model", type:"string", label:"专用视觉模型（留空使用辅助模型）"},
      {name:"vision_base_url", type:"string", label:"接口地址"},
      {name:"vision_api_key", type:"string", label:"接口密钥", secret:true}]};
  const visionButton = cardSettings(vision);
  await visionButton.click({currentTarget:visionButton});
  assert.ok(editor.open);
  const visionFields = $("#edit-fields").elements;
  assert.equal(visionFields.vision_model.autofocus, true);
  assert.equal(visionFields.vision_model.parent.children[0], "视觉模型");
  assert.equal(visionFields.vision_base_url.placeholder, "留空复用主模型网关");
  assert.ok(!visionFields.vision_base_url.autofocus);
  assert.equal(visionFields.vision_api_key.type, "password");
  assert.equal(visionFields.vision_api_key.placeholder, "留空复用主模型密钥");
  editor.close();
  const savedKey = skillSettingsFields({...vision, secret_fields_set:["vision_api_key"]})[2].elements;
  assert.equal(savedKey.vision_api_key.value, "");
  assert.match(savedKey.vision_api_key.placeholder, /留空保留/);
  assert.equal(savedKey.__clear_vision_api_key.type, "checkbox");
  const speechButton = cardSettings({kind:"capability", id:"asr", name:"语音识别", config:{},
    settings:[{name:"asr_python", type:"string", label:"解释器路径"},
      {name:"asr_model_dir", type:"string", label:"语音模型目录"}]});
  await speechButton.click({currentTarget:speechButton});
  const speechFields = $("#edit-fields").elements;
  assert.ok(editor.open && speechFields.asr_python.autofocus);
  assert.equal(speechFields.asr_python.parent.children[0], "解释器路径");
  assert.match(speechFields.asr_python.placeholder, /Python/);
  assert.equal(speechFields.asr_model_dir.parent.children[0], "语音模型目录");
  assert.match(speechFields.asr_model_dir.placeholder, /model[.]bin/);
  editor.close();
  for (const [id, name, type, placeholder] of [
    ["dice", "max_dice_count", "integer", "1–500"], ["web_search", "max_results", "integer", "1–10"],
    ["media_gen", "image_timeout", "integer", "15–300"], ["bilibili_video", "asr_python", "string", "Python"],
  ]) {
    const settings = cardSettings({...skill, id, name:id, config:{}, settings:[{name, type, label:"选项"}]});
    await settings.click({currentTarget:settings});
    assert.ok(editor.open && $("#edit-fields").elements[name].placeholder.includes(placeholder));
    editor.close();
  }
  const note = h("textarea", {name:"note"});
  showEditor("编辑", [h("input", {type:"hidden"}), h("input", {disabled:true}), note], () => {});
  assert.equal(note.autofocus, true);
  editor.close();

  showMood = false;
  scopes.memories = "all";
  jobState = "retry_wait";
  const fixtures = {
    memories: [{tier:"context", group_id:"123"}, {tier:"recent_batches", group_id:"private:42",
      messages:[], replies:[], already_answered:[]}],
    members: ["11","11","22"].map((user_id, i) => ({user_id, group_id:String(i+1)})),
    jobs: [],
  };
  for (const resource of ["memories", "jobs", "members"]) {
    page = resource === "jobs" ? "records" : resource;
    if (page === "records") recordType = resource;
    const starts = [];
    fetch = async url => {
      if (url === "/api/jobs/summary") return response({items:[{category:"timeout", retrying:1, stopped:0}]});
      const {pathname, searchParams} = new URL(url, "http://localhost");
      assert.equal(pathname, "/api/" + resource);
      if (resource === "jobs") assert.equal(searchParams.get("state"), "retry_wait");
      const start = Number(searchParams.get("offset"));
      starts.push(start);
      const total = resource === "members" ? 53 : resource === "jobs" ? 0 : 50;
      return response({total, items:start >= total ? [] : fixtures[resource]});
    };
    await refresh({viewOnly:true, nextOffset:resource === "members" ? 100 : 50});
    assert.deepEqual(starts, resource === "members" ? [100, 50] : [50, 0]);
    assert.equal(offset, starts[1]);
    if (resource === "memories") {
      const badges = [...$("#content").descendants()].filter(node => node.className === "badge subtle");
      assert.deepEqual(badges.map(node => node.children[0]), ["群 123", "私聊 42"]);
    }
    if (resource === "jobs") assert.ok($("#content").querySelector(".popover-details").querySelector(".popover-panel"));
  }
  const editors = [...$("#content").descendants()].filter(node => node.className === "member-name");
  editors[0].children[0].value = " Alice ";
  editors[2].children[0].value = "draft";
  const saves = [];
  fetch = async (url, options) => {
    saves.push([url, options.method]);
    return response({updated:2, preferred_name:"Alice"});
  };
  editors[0].submit({preventDefault(){}});
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(saves, [["/api/members/11?conversation_id=all", "PATCH"]]);
  assert.deepEqual(editors.map(form => form.children[0].value), ["Alice", "Alice", "draft"]);
  fetch = () => new Promise(resolve => { release = resolve; });
  for (const edited of [0, 1]) {
    editors[0].children[0].value = " Bob ";
    editors[0].submit({preventDefault(){}});
    await new Promise(resolve => setImmediate(resolve));
    editors[edited].children[0].value = "new draft";
    release(response({updated:2, preferred_name:"Bob"}));
    await new Promise(resolve => setImmediate(resolve));
    const expected = ["Bob", "Bob", "draft"];
    expected[edited] = "new draft";
    assert.deepEqual(editors.map(form => form.children[0].value), expected);
  }
  clearTimeout(toastTimer);
  page = "records";
  offset = 0;

  fetch = url => url === "/api/config" ? new Promise(resolve => { release = resolve; }) :
    Promise.resolve(response({items:[]}));
  const stale = refresh();
  fetch = fast;
  await loadRecords();
  release(response({revision:0}));
  await stale;
  assert.equal(config.revision, 1);
  assert.equal($("#content").getAttribute("aria-busy"), "false");

  const retries = [];
  fetch = async (url, options) => {
    if (url.startsWith("/api/events?")) return response({total:1,
      items:[{kind:"runtime", time:1, summary:"检查完成", details:{count:2, job_id:"hidden"}}]});
    if (url.startsWith("/api/messages?")) {
      assert.match(url, /conversation_id=web%3Aprivate%3Alocal/);
      return response({total:1, items:[{user_id:"user", recalled:true, time:1,
        message:{display_name:"本地", text:"历史消息"}}]});
    }
    if (options.method === "POST") retries.push([url, JSON.parse(options.body)]);
    if (url.startsWith("/api/jobs?")) return response({total:1,
      items:[{kind:"reply", id:"one", state:"retry_wait", attempts:1, failed_rounds:1}]});
    return response({items:[]});
  };
  recordType = "events";
  await loadRecords();
  assert.ok(control("检查完成") && control("数量：2"));
  assert.ok(!visibleLabels().some(label => label.includes("hidden")));
  scopes.records = "web:private:local";
  const historyTab = control("聊天记录");
  await historyTab.click({currentTarget:historyTab});
  assert.ok(control("历史消息") && control("已撤回"));
  assert.equal(scopes.members, "all");
  const jobsTab = control("后台任务");
  await jobsTab.click({currentTarget:jobsTab});
  const retry = control("重试");
  await retry.click({currentTarget:retry});
  assert.deepEqual(retries, [["/api/jobs/one/retry", {}]]);

  dirty = true;
  location.hash = "#main";
  await navigate();
  assert.equal(location.hash, "#records");
  assert.equal(dirty, true);
  assert.ok($("#main").focused);

  page = "activity-qq";
  settings.private_ids = [];
  qqTab = "sessions";
  await loadChannels(activity);
  noActivityBreadcrumb();
  const addSession = $("#content").querySelector(".channel-add");
  const sessionTable = $("#content").querySelector(".table-wrap");
  assert.ok(addSession && sessionTable && nodesInView().indexOf(addSession) < nodesInView().indexOf(sessionTable));
  assert.ok(addSession.elements.kind && addSession.elements.target);
  qqTab = "settings";
  await loadChannels({settings_sections:[{title:"QQ",fields:[
    {key:"owner_initiative_interval_minutes", type:"number", label:"间隔"}
  ]}]});
  const content = $("#content").children;
  const active = [...$("#content").descendants()].find(node => node["aria-pressed"] === "true");
  await active.click({currentTarget:active});
  assert.equal($("#content").children, content);
  assert.equal(dirty, true);
  assert.equal($("#content").elements.owner_initiative_interval_minutes.max, 1440);
  assert.ok($("#content").elements.owner_initiative_interval_minutes.parent.children[1].children.includes("分钟"));

  settings.embedding_provider = "api";
  await loadConfig("retrieval", navSeq);
  const fields = $("#content").elements;
  const sync = $("#header-extra").children[0];
  fields.embedding_key.value = "draft";
  const select = provider => {
    fields.embedding_provider.value = provider;
    fields.embedding_provider.change();
  };
  select("none");
  assert.ok(sync.disabled && fields.embedding_key.disabled && fields.local_threads.disabled);
  select("local");
  assert.ok(sync.disabled && fields.embedding_key.disabled && !fields.local_threads.disabled);
  select("api");
  assert.ok(!sync.disabled && !fields.embedding_key.disabled && fields.local_threads.disabled);
  assert.equal(fields.embedding_key.value, "draft");
  status.preview_mode = true;
  select("api");
  assert.ok(sync.disabled);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    run_web_ui_checks(checks)


def test_static_navigation_only_exposes_core_pages():
    web = Path(__file__).parents[1] / "src/buwubot/web"
    html = (web / "index.html").read_text(encoding="utf-8")
    script = (web / "app.js").read_text(encoding="utf-8")
    assert re.findall(r'data-page="([^"]+)"', html) == [
        "overview", "chat", "memories", "records",
        "tools", "capabilities", "activities", "config", "memory-settings",
    ]
    for group in ("工作台", "核心", "插件", "系统"):
        assert f"<h2>{group}</h2>" in html
    assert 'href="#chat" data-page="chat"' in html
    assert not re.search(r'<(?:link|script|img) [^>]*(?:src|href)="(?:https?:)?//', html)
    assert 'href="#members"' not in html
    group = re.search(r'<details id="feature-group" hidden>(.*?)</details>', html, re.DOTALL)
    assert group and '<summary ' in group[1] and 'aria-controls="feature-nav"' in group[1]
    assert '<div id="feature-nav"></div>' in group[1]
    assert "capability-nav" not in html and "扩展功能" in group[1]
    assert "config.settings.sticker_" not in script
    assert '#stickers' not in html
    assert "#activity-qq" not in html + script
    assert "learningPanel" not in script


def test_tablet_and_mobile_job_summary_stays_in_flow():
    css = (Path(__file__).parents[1] / "src/buwubot/web/app.css").read_text(encoding="utf-8")
    assert "--canvas: #050507" in css and "--surface-inset: #040406" in css
    assert "@import" not in css
    assert "#feature-group summary:focus-visible" in css
    assert "@media (min-width: 960px) and (min-height: 700px)" in css
    assert "height: calc(100dvh - var(--header-h))" in css
    assert re.search(r"\.pending-tasks \.table-wrap\s*\{[^}]*overflow-y: auto", css)
    for transition in re.findall(r"transition:\s*([^;]+);", css):
        assert all(part.strip().split()[0] in {"transform", "opacity", "none"} for part in transition.split(","))
    assert "prefers-reduced-motion: reduce" in css and ":focus-visible" in css
    assert "@media (hover: hover) and (pointer: fine)" in css
    assert "transform: scale(0.97)" in css
    narrow = css.split("@media (max-width: 1024px) {", 1)[1].split("@media", 1)[0]
    assert ".popover-details[open]" in narrow
    panel = narrow.split(".popover-panel {", 1)[1].split("}", 1)[0]
    assert "position: static" in panel and "min-width: 0" in panel and "max-width: 100%" in panel
