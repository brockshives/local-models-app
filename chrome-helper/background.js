// Local Models helper. The Local Models app on this PC cannot reach into Chrome by itself without Chrome asking
// "Allow remote debugging?" on every connection. This extension is the other way in: it asks the app (on
// 127.0.0.1 only, with a pass key written into config.js when the app set this folder up) whether there is
// anything to do, does it in a tab, and reports back. It never does anything the app did not ask for, and the
// app only asks when a model in a conversation uses its browser tools.
//
// What it can be asked to do: list tabs, open a tab, bring a tab to the front, and send Chrome DevTools commands
// to a tab (read the page, click, type, take a picture). While it is attached to a tab, Chrome shows its own bar
// across the top of that tab saying so.
importScripts("config.js");                     // defines LM = { port, key }
const BASE = `http://127.0.0.1:${LM.port}/ext`;
const attached = new Set();
const tabOf = session => +String(session || "").replace("tab-", "");

function tell(path, body) {
  return fetch(BASE + path, { method: "POST", headers: { "X-LM-Ext": LM.key, "Content-Type": "application/json" }, body: JSON.stringify(body) });
}

async function run({ method, params = {}, session }) {
  if (method === "Browser.getVersion") return { product: navigator.userAgent, via: "Local Models helper" };
  if (method === "Target.getTargets") {
    const tabs = await chrome.tabs.query({});
    return { targetInfos: tabs.map(t => ({ targetId: "tab-" + t.id, type: "page", title: t.title || "", url: t.url || "", openerId: t.openerTabId ? "tab-" + t.openerTabId : undefined })) };
  }
  if (method === "Target.createTarget") {
    // Chrome can be running with no window at all (everything closed, still in the background): a tab needs one.
    const windows = await chrome.windows.getAll({ windowTypes: ["normal"] });
    if (!windows.length) {
      const made = await chrome.windows.create({ url: params.url, focused: true });
      return { targetId: "tab-" + made.tabs[0].id };
    }
    const tab = await chrome.tabs.create({ url: params.url, active: true });
    return { targetId: "tab-" + tab.id };
  }
  if (method === "Target.attachToTarget") {
    const id = tabOf(params.targetId);
    if (!attached.has(id)) { await chrome.debugger.attach({ tabId: id }, "1.3"); attached.add(id); }
    return { sessionId: "tab-" + id };
  }
  if (method === "Page.bringToFront") {
    const tab = await chrome.tabs.update(tabOf(session), { active: true });
    await chrome.windows.update(tab.windowId, { focused: true });
    return {};
  }
  if (method === "LM.version") return { helper: 3, history: !!chrome.history, cache: !!chrome.browsingData, downloads: !!chrome.downloads };
  if (method === "LM.forget") {
    // Clear: take what a model's tab left in this Chrome away again. Three things, all tied to the exact addresses the
    // model's tab was at (params.urls) since the conversation began (params.since, in milliseconds):
    //   - those addresses out of the history
    //   - Chrome's cached copies of those sites' pages (the cache only: cookies and sign-ins are not touched)
    //   - files Chrome itself downloaded from one of those addresses, and their lines in the downloads list
    const urls = params.urls || [], seen = new Set(urls);
    let forgotten = 0, cache = false, downloads = 0;
    for (const url of urls) { try { await chrome.history.deleteUrl({ url }); forgotten++; } catch (e) {} }
    const origins = [...new Set(urls.map(u => { try { return new URL(u).origin; } catch (e) { return null; } }).filter(Boolean))];
    if (origins.length && chrome.browsingData) {
      try { await chrome.browsingData.remove({ origins, since: params.since || 0 }, { cache: true, cacheStorage: true }); cache = true; } catch (e) {}
    }
    if (chrome.downloads && params.since) {
      try {
        for (const item of await chrome.downloads.search({ startedAfter: new Date(params.since).toISOString() })) {
          if (!(seen.has(item.referrer) || seen.has(item.url) || seen.has(item.finalUrl))) continue;
          try { await chrome.downloads.removeFile(item.id); } catch (e) {}      // the file itself, if it is still there
          try { await chrome.downloads.erase({ id: item.id }); downloads++; } catch (e) {}
        }
      } catch (e) {}
    }
    return { forgotten, cache, downloads };
  }
  if (method === "LM.reload") { setTimeout(() => chrome.runtime.reload(), 300); return {}; }      // pick up a newer copy of this helper
  if (method === "LM.release") {                // let go of every tab, so Chrome's "is debugging" bar goes away
    for (const id of [...attached]) { try { await chrome.debugger.detach({ tabId: id }); } catch (e) {} attached.delete(id); }
    return {};
  }
  return await chrome.debugger.sendCommand({ tabId: tabOf(session) }, method, params);
}

chrome.debugger.onEvent.addListener((source, method, params) => {
  if (method === "Page.javascriptDialogOpening") tell("/event", { method, params, sessionId: "tab-" + source.tabId }).catch(() => {});
});
chrome.debugger.onDetach.addListener(source => {
  attached.delete(source.tabId);
  tell("/event", { method: "Target.detachedFromTarget", params: { sessionId: "tab-" + source.tabId } }).catch(() => {});
});

let asking = false;
async function ask() {
  if (asking) return;
  asking = true;
  try {
    for (;;) {
      let job;
      try {
        const reply = await fetch(BASE + "/next", { headers: { "X-LM-Ext": LM.key } });   // the app holds this open up to 20 s
        if (!reply.ok) break;
        job = await reply.json();
      } catch (e) { break; }                    // the app is not running; the alarm below asks again in 30 s
      await chrome.runtime.getPlatformInfo();   // tells Chrome this helper is still in use, so it is not put to sleep
      if (!job || !job.id) continue;
      let out;
      try { out = { id: job.id, result: await run(job) }; }
      catch (e) { out = { id: job.id, error: String((e && e.message) || e) }; }
      try { await tell("/result", out); } catch (e) {}
    }
  } finally { asking = false; }
}

// The app's "wake" page: opened when the app wants this helper right now instead of at the next 30-second check.
// It closes that page again, unless the page is the only tab of its window: closing the last tab closes the window,
// and when the app had to start Chrome to wake this helper that is the whole browser (2026-12-21: Chrome flashed
// open and shut, and every command after it went unanswered). Then the page is turned into an empty tab instead.
chrome.tabs.onUpdated.addListener(async (tabId, change, tab) => {
  ask();
  if (!(change.url || tab.url || "").startsWith(BASE + "/wake")) return;
  try {
    const others = await chrome.tabs.query({ windowId: tab.windowId });
    if (others.length > 1) await chrome.tabs.remove(tabId);
    else await chrome.tabs.update(tabId, { url: "chrome://newtab/" });
  } catch (e) {}
});
chrome.tabs.onCreated.addListener(ask);
chrome.tabs.onActivated.addListener(ask);
chrome.alarms.create("ask", { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener(ask);
chrome.runtime.onStartup.addListener(ask);
chrome.runtime.onInstalled.addListener(ask);
ask();
