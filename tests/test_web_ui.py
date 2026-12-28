"""Exercise real view loaders with controllable responses and a small DOM stand-in."""

import shutil
import subprocess
from pathlib import Path

import pytest


def test_async_views_and_conversation_isolation():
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
  append(...values) {
    for (const child of values) if (child instanceof Node) child.parent = this;
    this.children.push(...values);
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
    return [...this.descendants()].find(node => node.className?.split(" ").includes(selector.slice(1)));
  }
  replaceChildren(...values) { this.children = values; }
  setAttribute(key, value) { this[key] = value; }
  getAttribute(key) { return this[key]; }
  addEventListener(key, handler) { this[key] = handler; }
  focus() { this.focused = true; }
}
const document = {
  querySelector(key) {
    if (!nodes.has(key)) nodes.set(key, new Node());
    return nodes.get(key);
  },
  querySelectorAll: () => [],
  createElement: () => new Node(),
  createElementNS: () => new Node(),
  createDocumentFragment: () => new Node(),
};
const window = new Node();
const location = {hash:"#records"};
const history = {replaceState: (_, __, hash) => { location.hash = hash; }};
const response = data => ({ok:true, json:async () => data});
const settings = {group_ids:[]};
let fetch = async url => response(url === "/api/config" ?
  {settings, memory_schema_version:2, revision:1} : {items:[], total:0});
"""
    checks = r"""
(async () => {
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(page, "records");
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

  page = "records";
  let release;
  const fast = fetch;
  fetch = () => new Promise(resolve => { release = resolve; });
  const slow = refresh({viewOnly:true, nextOffset:50});
  fetch = fast;
  recordType = "members";
  await loadRecords();
  const rendered = $("#content").children;
  release(response({items:[],total:100}));
  await slow;
  assert.equal($("#content").children, rendered);
  assert.equal(offset, 0);
  fetch = async () => { throw Error("offline"); };
  await assert.rejects(refresh({viewOnly:true, nextOffset:50}), /offline/);
  assert.equal(offset, 0);
  assert.equal($("#content").getAttribute("aria-busy"), "false");

  page = "stickers";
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
    return response({items, total});
  };
  await refresh({viewOnly:true, nextOffset:50});
  assert.deepEqual(requests.splice(0), [["removed", 50], [null, 0]]);
  assert.equal(stickerCategory, "");
  assert.equal(offset, 0);
  assert.ok($("#content").querySelector(".sticker-grid"));
  stickerCategory = "kept";
  await refresh({viewOnly:true, nextOffset:100});
  assert.deepEqual(requests, [["kept", 100], ["kept", 50]]);
  assert.equal(offset, 50);
  assert.equal(stickerCategory, "kept");
  assert.ok($("#content").querySelector(".sticker-grid"));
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

  dirty = true;
  location.hash = "#main";
  await navigate();
  assert.equal(location.hash, "#records");
  assert.equal(dirty, true);
  assert.ok($("#main").focused);

  page = "activity-qq";
  settings.private_ids = [];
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
    subprocess.run([node, "-"], input=harness + script.read_text(encoding="utf-8") + checks,
                   encoding="utf-8", check=True, timeout=15)
