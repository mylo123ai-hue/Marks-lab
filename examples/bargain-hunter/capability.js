"use strict";

// HAL's bounded, local command and persistence surface. Research is injected by
// the caller; this module never performs network access or contacts sellers.
const fs = require("node:fs");
const path = require("node:path");

const VERSION = 1;
const STATE_PATH = path.join(__dirname, "data", "watchlist.json");
const SEED = Object.freeze({
  id: "seed-sony-psp-1000",
  product: "Sony PSP-1000 Original/Fat",
  model: "PSP-1000 / Fat",
  condition: "Used, fully working",
  maxItemPrice: { currency: "GBP", amount: 50, comparator: "lt" },
  sellerRegion: "United Kingdom",
  deliveryRegion: "Northern Ireland",
  shipping: "Shown separately; not included in item price",
  active: true,
  createdAt: "2026-10-13",
  lastCheck: null,
  listingIds: [],
  listings: []
});

function freshState() { return { version: VERSION, items: [{ ...SEED, maxItemPrice: { ...SEED.maxItemPrice }, listingIds: [], listings: [] }] }; }

function validateState(state) {
  if (!state || state.version !== VERSION || !Array.isArray(state.items)) throw new Error("Central watchlist has an unsupported schema; it was left unchanged.");
  const ids = new Set();
  for (const item of state.items) {
    if (!item || typeof item.id !== "string" || ids.has(item.id) || typeof item.active !== "boolean" ||
        !item.maxItemPrice || item.maxItemPrice.currency !== "GBP" || !Number.isFinite(item.maxItemPrice.amount) ||
        !["lt", "lte"].includes(item.maxItemPrice.comparator) || !Array.isArray(item.listingIds) || !Array.isArray(item.listings)) {
      throw new Error("Central watchlist has invalid entries; it was left unchanged.");
    }
    ids.add(item.id);
  }
  return state;
}

function parseCommand(text) {
  const raw = String(text || "").trim();
  const lower = raw.toLowerCase();
  if (/^(?:what\s+are\s+you\s+watching|what(?:'s| is)\s+on\s+my\s+watchlist|list(?:\s+my)?\s+(?:watches|watchlist|searches)|show\s+my\s+watchlist)\b/.test(lower)) return { intent: "list" };
  if (/\b(?:stop looking|stop watching|stop the search|stop searching|stop this search)\b/.test(lower)) return { intent: "stop" };

  const criteria = {};
  const budget = lower.match(/(?:budget|max(?:imum)?(?: item price)?|under|below|less than|no more than)\s*(?:of|to|at)?\s*£?\s*(\d+(?:\.\d{1,2})?)/i) || lower.match(/£\s*(\d+(?:\.\d{1,2})?)\s*(?:budget|max(?:imum)?)/i);
  if (budget) criteria.maxItemPrice = { currency: "GBP", amount: Number(budget[1]), comparator: /no more than|at most|up to/i.test(lower) ? "lte" : "lt" };

  const model = raw.match(/\b(?:(?:the|my)\s+)?model\s+(?:to|as)\s+([\w-]+(?:\s+[\w-]+){0,3})/i);
  if (model) criteria.model = model[1].trim().replace(/[.!?]+$/, "");
  else if (/\b(?:psp\s*[- ]?1000|psp\s+fat|sony\s+psp)\b/i.test(raw)) {
    criteria.product = "Sony PSP-1000 Original/Fat";
    criteria.model = "PSP-1000 / Fat";
  }

  if (/\b(?:used|second[- ]hand|pre[- ]owned)\b/i.test(raw)) criteria.condition = /fully\s+working|working\s+fully|fully\s+functional/i.test(raw) ? "Used, fully working" : "Used";
  else if (/\b(?:new|sealed)\b/i.test(raw)) criteria.condition = /sealed/i.test(raw) ? "New, sealed" : "New";
  else if (/\b(?:broken|for parts|not working)\b/i.test(raw)) criteria.condition = "Broken / for parts";
  const explicitCondition = raw.match(/\b(?:(?:the|my)\s+)?condition\s+(?:to|as)\s+([^.!?]+)/i);
  if (explicitCondition && !criteria.condition) criteria.condition = explicitCondition[1].trim().slice(0, 160);

  const startsSearch = /\b(?:find|search|look for|watch for|keep an eye out for)\b/i.test(raw);
  if (startsSearch || Object.keys(criteria).length) {
    const target = raw.match(/\b(?:find|search(?:\s+for)?|look\s+for|watch\s+for|keep\s+an\s+eye\s+out\s+for)\s+(.+)/i);
    if (target && !criteria.product && !criteria.model) {
      const q = target[1].replace(/\b(?:under|below|less than|budget|max(?:imum)?|used|new)\b.*/i, "").trim().replace(/[.!?]+$/, "");
      if (q) criteria.product = q.slice(0, 120);
    }
    return { intent: "search", criteria };
  }
  return { intent: "unknown" };
}

function normalizeListing(input) {
  const listingId = typeof input?.listingId === "string" && input.listingId.trim() ? input.listingId.trim() : null;
  if (!listingId) return null;
  let url = null;
  if (typeof input.url === "string") {
    try { const parsed = new URL(input.url); if (["https:", "http:"].includes(parsed.protocol)) url = parsed.href; } catch { /* unknown */ }
  }
  const price = input.itemPriceGBP === null || input.itemPriceGBP === undefined || input.itemPriceGBP === "" ? NaN : Number(input.itemPriceGBP);
  const itemPriceGBP = Number.isFinite(price) && price >= 0 ? price : null;
  const listedAt = typeof input.listedAt === "string" && !Number.isNaN(Date.parse(input.listedAt)) ? new Date(input.listedAt).toISOString() : null;
  const condition = typeof input.condition === "string" && input.condition.trim() ? input.condition.trim() : null;
  const niShipping = typeof input.niShipping === "string" && input.niShipping.trim() ? input.niShipping.trim() : null;
  const source = typeof input.source === "string" && input.source.trim() ? input.source.trim() : null;
  return { listingId, source, url, itemPriceGBP, listedAt, condition, niShipping,
    unknown: [!source && "source", !url && "listing URL", itemPriceGBP === null && "item price", !listedAt && "listing date", !condition && "condition", !niShipping && "Northern Ireland shipping"].filter(Boolean) };
}

function createCapability(options = {}) {
  const statePath = options.statePath || STATE_PATH;
  const now = options.now || (() => new Date());
  function read() {
    if (!fs.existsSync(statePath)) return null;
    let parsed;
    try { parsed = JSON.parse(fs.readFileSync(statePath, "utf8")); }
    catch { throw new Error("Central watchlist JSON is malformed; it was left unchanged."); }
    return validateState(parsed);
  }
  function write(state) {
    fs.mkdirSync(path.dirname(statePath), { recursive: true });
    fs.chmodSync(path.dirname(statePath), 0o755);
    const temp = `${statePath}.tmp-${process.pid}`;
    fs.writeFileSync(temp, `${JSON.stringify(state, null, 2)}\n`, { mode: 0o644 });
    fs.renameSync(temp, statePath);
    fs.chmodSync(statePath, 0o644);
  }
  function initialize() {
    const current = read();
    if (current) return current;
    const state = freshState();
    write(state);
    return state;
  }
  function command(text) {
    const state = initialize();
    const parsed = parseCommand(text);
    if (parsed.intent === "list") return { intent: "list", state };
    const item = state.items[0];
    if (parsed.intent === "stop") {
      item.active = false;
      write(state);
      return { intent: "stop", state, reply: "Stopped the active search." };
    }
    if (parsed.intent !== "search") return { intent: "unknown", state, reply: "I couldn't identify a watchlist action. Try a search, a budget or model change, ‘what are you watching?’, or ‘stop looking’." };
    Object.assign(item, Object.fromEntries(Object.entries(parsed.criteria).filter(([key]) => key !== "maxItemPrice")));
    if (parsed.criteria.maxItemPrice) item.maxItemPrice = parsed.criteria.maxItemPrice;
    item.active = true;
    write(state);
    return { intent: "search", state, requiresSearch: true, reply: options.search ? null : "Watch saved. Live-source search is unavailable in this session, so no listings were checked." };
  }
  function recordSearch(results, checkedAt = now()) {
    const state = initialize();
    const item = state.items[0];
    const date = checkedAt instanceof Date ? checkedAt : new Date(checkedAt);
    if (Number.isNaN(date.getTime())) throw new Error("Search check time must be a valid date.");
    item.lastCheck = date.toISOString();
    const before = item.listingIds.length;
    const seen = new Set(item.listingIds);
    for (const result of Array.isArray(results) ? results : []) {
      const listing = normalizeListing(result);
      if (!listing || seen.has(listing.listingId)) continue;
      seen.add(listing.listingId);
      item.listingIds.push(listing.listingId);
      item.listings.push(listing);
    }
    write(state);
    return { state, added: item.listingIds.length - before };
  }
  async function search(text) {
    const result = command(text);
    if (result.intent !== "search" || !result.requiresSearch) return result;
    if (typeof options.search !== "function") return { ...result, unavailable: true, reply: "Watch saved. Live-source search is unavailable in this session, so no listings were checked." };
    const listings = await options.search({ ...result.state.items[0] });
    const recorded = recordSearch(listings);
    return { ...result, state: recorded.state, unavailable: false, added: recorded.added };
  }
  return { initialize, read: () => initialize(), command, search, recordSearch, statePath };
}

module.exports = { VERSION, STATE_PATH, SEED, parseCommand, normalizeListing, createCapability };

if (require.main === module) {
  const capability = createCapability();
  const commandText = process.argv.slice(2).join(" ");
  if (!commandText || commandText === "--init") {
    const state = capability.initialize();
    console.log(JSON.stringify({ initialized: true, statePath: capability.statePath, itemCount: state.items.length }));
  } else {
    const result = capability.command(commandText);
    console.log(JSON.stringify({ intent: result.intent, requiresSearch: Boolean(result.requiresSearch), reply: result.reply || null, state: result.state }, null, 2));
  }
}
