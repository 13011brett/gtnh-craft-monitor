--[[
  network_browser.lua - periodically scans the full ME network's item
  contents and reports them to the server, powering the site's Network
  tab (searchable/sortable browse of everything currently stored). With
  an ME Interface Terminal connected, it also reads every pattern on the
  network every hour or so (see run_pattern_scan).

  Deployed as an OpenOS rc service - lives at /etc/rc.d/network_browser.lua.
  Manage it with:
    rc network_browser start    - start now, this boot only
    rc network_browser stop     - stop it (finishes any scan already in
                                   progress first, then stops rather than
                                   starting the next one - see service_loop)
    rc network_browser enable   - also auto-start on every future boot
    rc network_browser status   - is it currently running
  This is a SEPARATE, independent service from craft_monitor.lua and
  power_monitor.lua - own timing, doesn't know about either of them.
  start_monitors.lua is retired - each script is its own rc service now,
  managed independently rather than launched together as threads from
  one hand-rolled launcher script.

  WHY THIS APPROACH, CONFIRMED THROUGH ACTUAL TESTING (not just reading
  the source):
    - getItemsInNetwork() (the plain bulk call) converts the ENTIRE
      network before returning anything - one huge table, no way to
      bound its size. Repeatedly OOM'd this exact computer.
    - allItems() (the memory-safe iterator OC added for this reason) has
      its own, separate problem: it's a stateful Java iterator held open
      across thousands of individual calls, and a live network changing
      underneath it (crafting, import/export buses - i.e. any real base)
      corrupts it mid-walk. Confirmed via repeated testing: wildly
      inconsistent item counts between runs (as low as 22% of the true
      total), sometimes with zero reported errors - it doesn't just fail
      loudly, it can silently claim to be done when it isn't.
    - getItemsInNetworkById(idList) - found in a third-party exporter
      (uncountablyinfinite1056/oc-influxdb-exporter) and confirmed
      against the real Scala source - filters on raw item identity
      BEFORE converting, and is stateless per call (no iterator to
      invalidate). Tested twice on a real ~6,000-item network: matched
      the true count both times (6091 and 6085 vs a confirmed 6084),
      zero batch errors either run.
    - The remaining risk was memory for the CANDIDATE list itself - an
      early version held the whole ~10,885-entry catalog in memory via
      require(), leaving only ~850KB free at the low point on this
      computer's ~4MB ceiling. Streaming the catalog from disk too (this
      script) roughly doubled that margin to ~1.9MB in testing - real
      headroom, not just "happened not to crash."

  config.lua and item_catalog.txt are NOT loaded
  relative to this script anymore - this script now lives in /etc/rc.d/,
  and whether OpenOS's require() directory search still finds files
  alongside a script loaded through rc's own sandboxed loader (rather
  than run directly) isn't something that could be confirmed without a
  real OC environment to test against, given the track record of that
  kind of assumption in this project. Using absolute paths (dofile()
  instead of require() for config.lua, an absolute CATALOG_PATH)
  sidesteps the question entirely rather than depending on unverified
  path-search behavior. Update the paths below if your files live
  somewhere other than /home/. json.lua and http.lua ARE require()'d,
  but that's a different, reliable case - see json.lua's own header for
  why (an absolute /usr/lib/?.lua entry in OpenOS's own package.path,
  not resolved relative to wherever the calling script lives).
]]

local component = require("component")
local computer = require("computer")
local filesystem = require("filesystem")
local term = require("term")
local thread = require("thread")

local CONFIG_PATH = "/home/config.lua"
local configOk, config = pcall(dofile, CONFIG_PATH)
if not configOk then
  print("[network_browser] Could not load " .. CONFIG_PATH .. " - make sure")
  print("  it exists at that path (edit CONFIG_PATH near the top of this")
  print("  script if you keep it somewhere else). Error: " .. tostring(config))
  return
end

-- Real libraries, not dofile()'d by absolute path like config.lua
-- above - see json.lua's own header for why require() is reliable here
-- specifically (an absolute package.path entry, /usr/lib/?.lua, not the
-- directory-relative search that's uncertain under rc) even though
-- dofile() is still used for config.lua. Deploy both to /usr/lib/ for
-- this to find them. json.lua was previously its own local copy in
-- this file, including a literal copy-paste of json_decode from
-- craft_monitor.lua when the scan-token work needed it; http.lua was
-- previously bundled into shared_config.lua alongside the config
-- values (a version-skew check used to live right here, guarding
-- against an old shared_config.lua missing request_with_timeout - no
-- longer needed now that http.lua is its own dedicated file: it either
-- has that function or fails to require() at all, caught below).
local jsonOk, json = pcall(require, "json")
if not jsonOk then
  print("[network_browser] Could not require(\"json\") - make sure json.lua is")
  print("  deployed to /usr/lib/json.lua. Error: " .. tostring(json))
  return
end

local httpOk, http = pcall(require, "http")
if not httpOk then
  print("[network_browser] Could not require(\"http\") - make sure http.lua is")
  print("  deployed to /usr/lib/http.lua. Error: " .. tostring(http))
  return
end
local json_encode = json.json_encode
local json_decode = json.json_decode

-- ===================== CONFIG =====================
local CONFIG = {
  URL          = config.SERVER_URL .. "/api/network",  -- base path, /scan/start etc. appended
  API_KEY      = config.API_KEY,
  CATALOG_PATH = "/home/item_catalog.txt",  -- absolute path - see the
                                             -- header comment on why this
                                             -- isn't relative anymore
  BATCH_SIZE   = 100,     -- candidate IDs per getItemsInNetworkById() call:
                          -- the whole result sits in memory until it's
                          -- sent, and a GT id can bring back hundreds of
                          -- stacks, so this bounds the scan's peak
  WATCH_BATCH_SIZE = 1,   -- the same, for the stock-rule checks (see
                          -- run_watch): their ids are mostly GT
                          -- materials, each one a big result on its own
  RESULT_CHUNK_SIZE = 100,  -- max ITEMS json_encode'd/POSTed at once,
                            -- independent of BATCH_SIZE - see the
                            -- comment above the sub-chunking loop below
                            -- for why these can't be the same number
  DELAY_BETWEEN_BATCHES_SECONDS = 0.1,
  SCAN_INTERVAL_SECONDS = 600,  -- 10 min between full scans - this data
                                  -- doesn't need to be anywhere near as
                                  -- fresh as crafting status, and a scan
                                  -- costs real time (up to 10 minutes)
  WATCH_INTERVAL_SECONDS = 60,  -- between full scans, how often to check
                                -- just the items with a stock rule on them
                                -- (see run_watch); 0 turns it off
  PATTERN_SCAN_INTERVAL_SECONDS = 3600,  -- how often to read every pattern
                                         -- (see run_pattern_scan), if an ME
                                         -- Interface Terminal is connected;
                                         -- 0 turns it off
  PATTERN_CHUNK_SIZE = 20,  -- patterns per POST: a crafting pattern
                            -- carries its NBT, a few KB with 9 inputs
  CHUNK_MAX_BYTES = 64 * 1024,  -- and at most this much JSON per POST,
                                -- for items and patterns alike, though one
                                -- bigger item still goes: the body is
                                -- built as one string, and 100 items with
                                -- big NBT ran a computer out of memory
  CRASH_RESTART_SECONDS = 30,  -- after an error kills the scan loop (see
                               -- service_loop), wait this long and start over
  MAX_CONSECUTIVE_ERRORS = 5,
  HTTP_TIMEOUT_SECONDS = 20,  -- see http.lua's request_with_timeout -
                              -- gives up on a request once nothing has
                              -- come back for this long, rather than that
                              -- call sitting there indefinitely
  SHOW_STATUS = false,  -- set true if you want the live status screen back -
                        -- same reasoning as power_monitor.lua's flag: two
                        -- screen-owning scripts fighting over one terminal
                        -- just flickers, only one should draw
}

-- Overrides from the network_browser table in config.lua, so local settings
-- survive `gcm update` replacing this file.
for key, value in pairs(config.network_browser or {}) do
  CONFIG[key] = value
end
-- ====================================================

local function find_me_component()
  for _, name in ipairs({"me_controller", "me_interface"}) do
    if component.isAvailable(name) then
      return component[name], name
    end
  end
  return nil, nil
end

-- is_array()/json_encode() now come from json.lua, loaded near
-- the top of this file.

local function post_json(path, body)
  local url = CONFIG.URL .. path
  return http.request_with_timeout(url, body, {
    ["Content-Type"] = "application/json",
    ["X-API-Key"] = CONFIG.API_KEY,
  }, CONFIG.HTTP_TIMEOUT_SECONDS)
end

-- json_decode() now comes from json.lua, loaded near the top
-- of this file - this script never needed to PARSE a response body
-- before (every endpoint it called used to just return {"ok": true}
-- with nothing worth reading back); the scan_token mechanism below is
-- the first time that changes.

-- Posts one result sub-chunk carrying the given scan token, and checks
-- the RESPONSE BODY for a stale-token rejection - not just whether the
-- HTTP round-trip itself succeeded. Returns (ok, message, rejected):
-- rejected=true means the server has explicitly told us this scan is no
-- longer the active one (a restart happened, or a newer scan started),
-- and the caller should stop posting further sub-chunks for THIS scan
-- entirely, rather than keep sending data nobody's listening for
-- anymore.
--
-- The rejection signal has to be read from the body, not the HTTP
-- status - confirmed directly from http.lua's own source:
-- request_with_timeout never inspects the status code at all, only
-- whether reading the response itself succeeded. A 200 with {"ok": false, ...} in the body and an actual
-- transport failure both come back as "the read succeeded", so the two
-- have to be told apart by decoding and checking the body every time.
--
-- The pattern scan's batches (post_scan_chunk("/patterns/batch", ...))
-- work the same way.
local function post_scan_chunk(path, payload)
  local sendOk, transportOk, body = pcall(function()
    return post_json(path, type(payload) == "string" and payload or json_encode(payload))
  end)
  if not sendOk then
    -- pcall itself failed (e.g. json_encode threw - see the comment on
    -- the item sub-chunk loop below for why that's caught here, not
    -- left to propagate uncaught). transportOk here is actually pcall's
    -- own error message in this branch, not a real boolean.
    return false, transportOk, false
  end
  if not transportOk then
    return false, body, false
  end
  local decoded = json_decode(body)
  if decoded and decoded.ok == false and decoded.error == "stale_scan_token" then
    return false, "scan rejected by server (stale_scan_token)", true
  end
  return true, body, false
end

-- items: a list of tables, or of items already JSON (then first..last
-- of them are sent).
local function post_result_subchunk(items, scanToken, first, last)
  if type(items[first or 1]) ~= "string" then
    return post_scan_chunk("/scan/batch", { items = items, scan_token = scanToken })
  end
  return post_scan_chunk("/scan/batch", '{"items":[' .. table.concat(items, ",", first, last)
    .. '],"scan_token":' .. json_encode(scanToken) .. "}")
end

-- The last index of the chunk of list (JSON strings) that starts at
-- first: at most maxCount of them, and at most CONFIG.CHUNK_MAX_BYTES
-- unless the first alone is more.
local function chunk_end(list, first, n, maxCount)
  local last, bytes = first, #list[first]
  while last < n and last - first + 1 < maxCount
      and bytes + 1 + #list[last + 1] <= CONFIG.CHUNK_MAX_BYTES do
    last = last + 1
    bytes = bytes + 1 + #list[last]
  end
  return last
end

-- getItemsInNetworkById() can answer nil (with a reason, as component
-- calls that fail softly do) instead of a list; the error that makes it.
local function not_a_list(result, reason)
  return "getItemsInNetworkById() returned " .. tostring(result)
    .. (reason ~= nil and (": " .. tostring(reason)) or "")
end

local function safe_free_memory()
  local ok, result = pcall(computer.freeMemory)
  if ok then return result end
  return nil
end

-- Same "modid:internalname" split as craft_monitor.lua, and the same
-- output field names (name=label, size, mod, internal, damage) - so the
-- server's existing _attach_item_icons() works unchanged on these items
-- too, no new icon-matching logic needed for this script.
local function split_mod_name(fullname)
  if not fullname then return nil, nil end
  local colon = fullname:find(":", 1, true)
  if not colon then return nil, fullname end
  return fullname:sub(1, colon - 1), fullname:sub(colon + 1)
end

-- NBT tags past this many (gzipped) bytes aren't forwarded: storage
-- cells and backpacks carry huge ones, and every scanned stack sits in
-- this computer's memory until its batch is sent. The server falls back
-- to telling those variants apart by label.
local MAX_TAG_BYTES = 2048

local function hex(bytes)
  return (bytes:gsub(".", function(c) return string.format("%02x", c:byte()) end))
end

local function simplify_item(item)
  local mod, internal = split_mod_name(item.name)
  -- hasTag: this stack has NBT, so AE2 may hold several stacks with this
  -- same name/damage that differ only in it (one crop's seeds with
  -- different stats, bees of different species). tag is that NBT, but
  -- OC only includes it with allowItemStackNBTTags = true in
  -- OpenComputers.cfg - a binary string, hex-encoded since json.lua
  -- can't carry raw bytes. The server keys each variant separately.
  local tag, tagTooLarge
  if item.hasTag and type(item.tag) == "string" then
    if #item.tag <= MAX_TAG_BYTES then
      tag = hex(item.tag)
    else
      tagTooLarge = true
    end
  end
  return {
    hasTag = item.hasTag and true or nil,
    tag = tag,
    tag_too_large = tagTooLarge,
    name = item.label or item.name or "?",
    size = item.size or 0,
    mod = mod,
    internal = internal,
    damage = item.damage,
    -- AE2's own convert() sets this deliberately - a 0-size entry with
    -- isCraftable=true means "no current stock, but a crafting pattern
    -- exists" (confirmed from source: aePotentialItem() specifically
    -- keeps these in the results rather than filtering them out). Without
    -- forwarding this, the page had no way to tell that apart from a
    -- genuinely-empty entry, showing a bare "0" for both.
    isCraftable = item.isCraftable and true or false,
    kind = "item",
  }
end

-- Fluids from getFluidsInNetwork() use "amount" instead of "size", but
-- everything downstream (formatQty, tooltips, sorting) already only
-- knows about "size" - normalized here rather than teaching every
-- consumer about a second field name. "name" for a fluid is a bare
-- registry name with no colon (confirmed early in this project via the
-- GT Fluid Discretizer investigation - Forge's fluid registry is flat,
-- not per-mod-namespaced like the Item registry), so split_mod_name()
-- already handles it correctly with zero changes: mod=nil, internal=
-- the bare name, which resolve_icon() already knows to look up in
-- fluids_by_key.
local function simplify_fluid(item)
  local mod, internal = split_mod_name(item.name)
  return {
    name = item.label or item.name or "?",
    size = item.amount or 0,
    mod = mod,
    internal = internal,
    damage = item.damage,
    isCraftable = item.isCraftable and true or false,
    kind = "fluid",
  }
end

-- Essentia from getEssentiaInNetwork(): name is the aspect's tag
-- ("ordo"), label its display name. The tag is what the ME Interface
-- Terminal calls it in a pattern too, so the two match on the server.
local function simplify_essentia(stack)
  return {
    name = stack.label or stack.name or "?",
    size = stack.amount or 0,
    internal = stack.name,
    isCraftable = false,
    kind = "essentia",
  }
end

-- ---------------------------------------------------------------------
-- Diagnostics for an intermittent hang: after ~2 hours of runtime
-- (several successful scan cycles), the script sometimes stops making
-- progress entirely - scan/start fires, in_progress stays true forever,
-- scan/finish never arrives. No OOM, and craft_monitor.lua/power_monitor.lua
-- keep running fine on the same computer the whole time - if the WHOLE
-- computer had frozen (hit OC's execution budget, a real deadlock, etc.)
-- those would stop updating too, since they share the same machine. That
-- points at one specific blocking call inside THIS thread never
-- returning, not a computer-wide issue - most plausibly a stalled
-- internet.request (a TCP connection that goes half-open or silent
-- without a clean close, which OC's internet card doesn't always reliably
-- time out on its own), though a stuck native getItemsInNetworkById/
-- getFluidsInNetwork call can't be ruled out without more evidence. This
-- is a real hypothesis, not a confirmed cause - the logging below is
-- what actually pins it down next time, rather than guessing further.
--
-- Written to a LOCAL FILE deliberately, not POSTed to the server: if the
-- hang genuinely turns out to be network-related, a network-dependent
-- log would be equally likely to hang trying to report the very failure
-- it's trying to capture. A local file has no such dependency, and the
-- LAST line ever written is exactly the answer - whatever checkpoint
-- never got a matching "done"/"failed" line after it is where the hang
-- actually is.
local DEBUG_LOG_PATH = "/home/network_browser_debug.log"
local DEBUG_LOG_MAX_BYTES = 200000  -- crude single-rotation cap, not a
                                     -- full multi-file scheme - this is
                                     -- for actively debugging one
                                     -- specific issue, not indefinite
                                     -- long-term logging

-- How long this computer has been up, as h:mm:ss: real time, where
-- os.date() reads the in-game clock, which runs 72x faster (http.lua).
local function uptime_text()
  local s = math.floor(computer.uptime())
  return string.format("%d:%02d:%02d", s // 3600, s // 60 % 60, s % 60)
end

-- Each line starts with the computer's uptime, so the gaps between them
-- are real time.
local function debug_log(msg)
  pcall(function()
    local line = string.format("[%s] %s\n", uptime_text(), msg)
    local f = io.open(DEBUG_LOG_PATH, "a")
    if not f then return end
    local size = f:seek("end")
    if size and size > DEBUG_LOG_MAX_BYTES then
      f:close()
      local f2 = io.open(DEBUG_LOG_PATH, "w")
      if f2 then
        f2:write("--- log rotated (exceeded " .. DEBUG_LOG_MAX_BYTES .. " bytes) ---\n")
        f2:write(line)
        f2:close()
      end
      return
    end
    f:write(line)
    f:close()
  end)
end

-- Updated throughout run_scan() and shown live on screen (not just at
-- the end of a scan) - if SHOW_STATUS is on and it hangs while you're
-- watching, this is the same thing the log file would tell you, just
-- visible in real time without needing to go read a file.
local currentPhase = "idle"
local scanStartUptime = nil

-- Free memory as "123k", for the debug log: the three scripts share one
-- computer's memory, and running out shows as an error in whichever one
-- allocates next - a falling number here is the warning.
local function free_memory_text()
  local free = safe_free_memory()
  return free and string.format("%dk", free // 1024) or "?"
end

local function set_phase(msg)
  currentPhase = msg
  local elapsed = scanStartUptime and (computer.uptime() - scanStartUptime) or 0
  debug_log(string.format("t=%.1fs mem=%s  %s", elapsed, free_memory_text(), msg))
  if CONFIG.SHOW_STATUS then
    term.clear()
    term.setCursor(1, 1)
    print("=== Network Browser ===")
    print(string.format("Scanning... (%.1fs elapsed)", elapsed))
    print("")
    print(currentPhase)
    print("")
    print("Free memory: " .. tostring(safe_free_memory()))
  end
end

-- The catalog follows the GTNH version picked on the server's Game data
-- page. scan/start reports that version (catalog_version); when it isn't
-- the one downloaded last, the server's catalog is downloaded again.
-- A failed download keeps the current catalog: scanning with a slightly
-- stale list beats not scanning. Servers without game data send no
-- version; scans then use CONFIG.CATALOG_PATH if there's a catalog there
-- (placed by hand, or installed by an older gcm), and fail otherwise.
--
-- The server's copy has its own file next to CONFIG.CATALOG_PATH, so a
-- hand-placed catalog is never overwritten.
local SERVER_CATALOG_PATH = (CONFIG.CATALOG_PATH:gsub("%.txt$", "")) .. ".server.txt"
local CATALOG_VERSION_PATH = SERVER_CATALOG_PATH .. ".version"

local function read_catalog_version()
  local f = io.open(CATALOG_VERSION_PATH, "r")
  if not f then
    return nil
  end
  local version = f:read("*l")
  f:close()
  return version
end

local function sync_catalog(version)
  if not version or version == read_catalog_version() then
    return
  end
  set_phase("Downloading the item catalog for GTNH " .. version .. "...")
  local tmp = SERVER_CATALOG_PATH .. ".tmp"
  local ok, err = http.download_to_file(CONFIG.URL .. "/catalog", tmp, {
    ["X-API-Key"] = CONFIG.API_KEY,
  }, CONFIG.HTTP_TIMEOUT_SECONDS)
  if not ok then
    debug_log("catalog download failed, keeping the current one: " .. tostring(err))
    filesystem.remove(tmp)
    return
  end
  filesystem.remove(SERVER_CATALOG_PATH)
  if not filesystem.rename(tmp, SERVER_CATALOG_PATH) then
    debug_log("couldn't move the new catalog into place")
    return
  end
  local f = io.open(CATALOG_VERSION_PATH, "w")
  if f then
    f:write(version)
    f:close()
  end
  debug_log("item catalog updated to " .. version)
end

-- The ME Interface Terminal patterns are read through (see Pattern
-- scans below), or nil.
local function find_interface_terminal()
  for address in component.list("me_interface_terminal", true) do -- luacheck: ignore 512 (the first one)
    return component.proxy(address)
  end
  return nil
end

-- Returns ok, result-or-error-message. On success, result is
-- {total_items=, total_errors=}.
local function run_scan(me)
  scanStartUptime = computer.uptime()
  set_phase("Calling scan/start...")
  -- The server waits longer before calling the last scan stale when the
  -- interval is set higher than usual.
  local ok1, result1 = post_json("/scan/start", json_encode({ scan_interval_seconds = CONFIG.SCAN_INTERVAL_SECONDS }))
  if not ok1 then
    debug_log("scan/start FAILED: " .. tostring(result1))
    return false, "scan/start failed: " .. tostring(result1)
  end
  local decoded1 = json_decode(result1)
  local scanToken = decoded1 and decoded1.scan_token
  if not scanToken then
    -- Older server without the scan_token mechanism, or a genuinely
    -- malformed response - either way, there's nothing safe to thread
    -- through the rest of this scan, so it aborts rather than proceeding
    -- with a scan the server can never actually validate as complete.
    debug_log("scan/start response missing scan_token: " .. tostring(result1))
    return false, "scan/start response missing a scan_token - can't safely proceed"
  end
  debug_log("scan/start OK, token=" .. scanToken)
  sync_catalog(decoded1.catalog_version)
  -- Ids that had hundreds of stacks in the last scan (gcm/inventory.py's
  -- HEAVY_ID_STACKS) each get a call of their own, like the catalog's
  -- blank lines give GT's big ids: bees, seeds and enchanted books
  -- differ only in NBT, so the catalog can't tell they're big.
  local heavy = {}
  for _, id in ipairs(type(decoded1.heavy_ids) == "table" and decoded1.heavy_ids or {}) do heavy[id] = true end
  decoded1 = nil

  set_phase("Opening item catalog...")
  local catalogPath = filesystem.exists(SERVER_CATALOG_PATH) and SERVER_CATALOG_PATH
    or CONFIG.CATALOG_PATH
  local f = io.open(catalogPath, "r")
  if not f then
    debug_log("couldn't open catalog")
    return false, "no item catalog: pick a GTNH version on the server's Game data page"
  end

  local totalItems = 0
  local totalErrors = 0
  -- The last of them, which scan/finish passes on: a refused scan's
  -- reason then reaches the server's log and Status card, not only this
  -- computer's debug log, which a busy network rotates within the hour.
  local lastError
  local consecutiveErrors = 0
  local batchNum = 0
  -- Every sub-chunk this scan ATTEMPTS to send, success or failure alike
  -- - incremented before the outcome of each post_result_subchunk() call
  -- is even known, not just on success. Sent to the server at
  -- scan/finish as chunks_sent, verified there against how many it
  -- actually received independently - counting only successes here
  -- would let a failed POST silently vanish from both sides' tallies,
  -- defeating the whole point of the comparison.
  local chunksSent = 0
  -- Set true the MOMENT the server tells us this scan is no longer the
  -- active one (a restart happened, or a newer scan started) - checked
  -- before every further POST below, so nothing keeps sending data for a
  -- scan the server has already discarded. See post_result_subchunk()
  -- and the server's own network_scan_finish() for the full mechanism
  -- this closes: a scan interrupted mid-way used to still get its
  -- (incomplete) results committed, silently recording every item that
  -- never got re-sent as "vanished" even though it never really left the
  -- network - confirmed as a real reported bug from that exact symptom.
  local scanRejected = false

  local carried  -- a heavy id read while a batch was filling: it starts the next
  while not scanRejected do
    -- Stream the candidate list from disk, same reasoning as the results
    -- below - never hold more than one batch's worth in memory. A blank
    -- line in the server's catalog ends a batch early: it puts one
    -- before and after each id with thousands of variants (GT's
    -- gt.metaitem.01, gt.blockmachines, ...), which the sorted catalog
    -- otherwise lines up in one call - see CATALOG_CALL_VARIANTS in
    -- gcm/gamedata.py.
    local batch = {}
    while #batch < CONFIG.BATCH_SIZE do
      local line = carried or f:read("*l")
      carried = nil
      if line == nil or (line == "" and #batch > 0) then break end
      if heavy[line] then
        if #batch > 0 then carried = line else batch[1] = line end
        break
      end
      if line ~= "" then batch[#batch + 1] = line end
    end
    if #batch == 0 then break end
    batchNum = batchNum + 1

    set_phase(string.format("Batch %d: calling getItemsInNetworkById() with %d candidate ids...", batchNum, #batch))
    local ok, result, reason = pcall(me.getItemsInNetworkById, batch)
    batch = nil
    if ok and type(result) ~= "table" then
      ok, result = false, not_a_list(result, reason)
    end
    set_phase(string.format("Batch %d: getItemsInNetworkById() returned (ok=%s, %s stacks)", batchNum,
      tostring(ok), ok and type(result) == "table" and tostring(#result) or "?"))

    if ok then
      consecutiveErrors = 0
      local count = #result
      totalItems = totalItems + count

      -- Chunk the RESULTS themselves before encoding/POSTing, separate
      -- from CONFIG.BATCH_SIZE (which only bounds how many candidate ids
      -- go into one getItemsInNetworkById call). Those aren't the same
      -- thing: some GT "mega" meta-items pack many distinct materials
      -- under one base item id, so a single candidate can expand into
      -- far more actual items than the candidate count would suggest.
      -- json_encode builds one big string via table.concat for whatever
      -- it's given - encoding an unexpectedly huge result in one shot is
      -- exactly what caused "not enough memory for buffer allocation",
      -- which is why post_result_subchunk() above wraps the whole
      -- encode+post in a pcall rather than calling json_encode bare.
      --
      -- Every stack is encoded before the first POST, each raw one let go
      -- as it's done: the raw tables take about three times the JSON's
      -- memory (~450 bytes a stack), and a POST waits on the network,
      -- which is when the other scripts run and allocate. A GT id's
      -- thousand stacks held through a dozen POSTs, while craft_monitor
      -- reported some big crafts, ran a computer out.
      local encoded = {}
      local encOk, encErr = pcall(function()
        for j = 1, count do
          encoded[j] = json_encode(simplify_item(result[j]))
          result[j] = nil
        end
      end)
      result = nil
      if not encOk then
        encoded = {}
        totalErrors = totalErrors + 1
        lastError = string.format("Batch %d: encoding %d stacks failed: %s", batchNum, count, tostring(encErr))
        debug_log(lastError)
      end
      pcall(collectgarbage, "collect")
      local subChunkNum = 0
      local n = #encoded  -- sent entries are cleared below, so # won't do after
      local first = 1
      while first <= n and not scanRejected do
        local last = chunk_end(encoded, first, n, CONFIG.RESULT_CHUNK_SIZE)
        subChunkNum = subChunkNum + 1
        set_phase(string.format("Batch %d: POSTing result sub-chunk %d (%d items)...", batchNum, subChunkNum, last - first + 1))
        chunksSent = chunksSent + 1
        local postOk, postErr, rejected = post_result_subchunk(encoded, scanToken, first, last)
        set_phase(string.format("Batch %d: sub-chunk %d POST returned (ok=%s)", batchNum, subChunkNum, tostring(postOk)))
        if rejected then
          scanRejected = true
          debug_log(string.format("scan rejected by server mid-scan (batch %d, sub-chunk %d) - aborting", batchNum, subChunkNum))
        elseif not postOk then
          totalErrors = totalErrors + 1
          lastError = "batch POST failed: " .. tostring(postErr)
          if CONFIG.SHOW_STATUS then print("[network_browser] " .. lastError) end
          debug_log(lastError)
        end
        for j = first, last do encoded[j] = nil end
        first = last + 1
        pcall(collectgarbage, "collect")
      end
    else
      totalErrors = totalErrors + 1
      consecutiveErrors = consecutiveErrors + 1
      lastError = string.format("Batch %d errored: %s", batchNum, tostring(result))
      debug_log(lastError)
      if consecutiveErrors >= CONFIG.MAX_CONSECUTIVE_ERRORS then
        f:close()
        return false, CONFIG.MAX_CONSECUTIVE_ERRORS .. " consecutive batch errors, last: " .. tostring(result)
      end
    end

    if not scanRejected then
      pcall(collectgarbage, "collect")
      set_phase(string.format("Batch %d done, sleeping %ss before next batch...", batchNum, CONFIG.DELAY_BETWEEN_BATCHES_SECONDS))
      os.sleep(CONFIG.DELAY_BETWEEN_BATCHES_SECONDS)
    end
  end
  f:close()

  if scanRejected then
    debug_log("Scan aborted early (stale_scan_token) - skipping fluids and scan/finish; the next scheduled scan will start fresh")
    return false, "scan rejected mid-way by server (stale_scan_token) - a restart or newer scan invalidated it"
  end

  set_phase("Item catalog exhausted, moving to fluids...")

  -- Fluids: a single bulk call, unlike items - getFluidsInNetwork() has
  -- no filtered/batched variant to begin with (confirmed from source:
  -- no fluid equivalent of getItemsInNetworkById exists), but real
  -- GTNH networks have far fewer distinct fluids than items (tens to
  -- low hundreds, not thousands), so the same bulk-call approach that
  -- OOM'd for ~6,000 items should be safely within bounds here. Still
  -- chunked on the way OUT (same RESULT_CHUNK_SIZE discipline as items)
  -- as cheap insurance in case that assumption is ever wrong for a
  -- particular network.
  -- Essentia (Thaumic Energistics) the same way, in the same chunks.
  -- getEssentiaInNetwork() is only there with Thaumic Energistics
  -- installed, and returns nil rather than a list when the network has
  -- no essentia storage to ask.
  local function bulk_scan(what, method, simplify)
    local total = 0
    if not me[method] then return total end
    set_phase("Calling " .. method .. "()...")
    local callOk, stacks = pcall(me[method])
    set_phase(method .. "() returned (ok=" .. tostring(callOk) .. ")")
    if not callOk then
      totalErrors = totalErrors + 1
      lastError = method .. "() failed: " .. tostring(stacks)
      debug_log(lastError)
      if CONFIG.SHOW_STATUS then print("[network_browser] " .. lastError) end
      return total
    end
    stacks = stacks or {}
    local count = #stacks
    total = count
    local subChunk = {}
    local subChunkNum = 0
    for j = 1, count do
      subChunk[#subChunk + 1] = simplify(stacks[j])
      stacks[j] = nil
      if (#subChunk >= CONFIG.RESULT_CHUNK_SIZE or j == count) and not scanRejected then
        subChunkNum = subChunkNum + 1
        set_phase(string.format("%s: POSTing sub-chunk %d (%d stacks)...", what, subChunkNum, #subChunk))
        chunksSent = chunksSent + 1
        local postOk, postErr, rejected = post_result_subchunk(subChunk, scanToken)
        set_phase(string.format("%s: sub-chunk %d POST returned (ok=%s)", what, subChunkNum, tostring(postOk)))
        if rejected then
          scanRejected = true
          debug_log("scan rejected by server mid-" .. what .. "-scan (stale_scan_token) - aborting")
        elseif not postOk then
          totalErrors = totalErrors + 1
          lastError = what .. " batch POST failed: " .. tostring(postErr)
          if CONFIG.SHOW_STATUS then print("[network_browser] " .. lastError) end
          debug_log(lastError)
        end
        subChunk = {}
        pcall(collectgarbage, "collect")
      end
    end
    return total
  end

  local totalFluids = bulk_scan("Fluids", "getFluidsInNetwork", simplify_fluid)
  local totalEssentia = 0
  if not scanRejected then
    set_phase("Fluids done, moving to essentia...")
    totalEssentia = bulk_scan("Essentia", "getEssentiaInNetwork", simplify_essentia)
  end

  if scanRejected then
    debug_log("Scan aborted during fluids/essentia (stale_scan_token) - skipping scan/finish; the next scheduled scan will start fresh")
    return false, "scan rejected mid-way by server (stale_scan_token) - a restart or newer scan invalidated it"
  end

  set_phase("Calling scan/finish...")
  -- Whether there's a terminal to read patterns with, so the page can
  -- suggest one instead of waiting for a pattern scan. Left out with
  -- pattern scans turned off.
  local terminal
  if (CONFIG.PATTERN_SCAN_INTERVAL_SECONDS or 0) > 0 then
    terminal = find_interface_terminal() ~= nil
  end
  local finishPayload = json_encode({ scan_token = scanToken, chunks_sent = chunksSent,
    total_errors = totalErrors, last_error = lastError, interface_terminal = terminal })
  local ok2, result2 = post_json("/scan/finish", finishPayload)
  if not ok2 then
    debug_log("scan/finish FAILED: " .. tostring(result2))
    return false, "scan/finish failed: " .. tostring(result2)
  end
  local decoded2 = json_decode(result2)
  if decoded2 and decoded2.ok == false then
    debug_log("scan/finish REJECTED by server (stale token): " .. tostring(decoded2.error))
    return false, "scan/finish rejected by server: " .. tostring(decoded2.error)
  end
  if decoded2 and decoded2.rejected == true then
    -- A DIFFERENT rejection shape than the stale-token case above -
    -- ok:true (the request itself was processed fine) but rejected:true
    -- (the server verified chunks_sent/total_errors and chose not to
    -- commit this scan's results). Still a failure from run_scan()'s own
    -- point of view - the caller cares whether the data actually landed,
    -- not just whether the HTTP calls succeeded.
    debug_log("scan/finish REJECTED by server (incomplete scan): " .. tostring(decoded2.reason))
    return false, "scan discarded by server as incomplete: " .. tostring(decoded2.reason)
  end
  debug_log(string.format("scan/finish OK - %d items, %d fluids, %d essentia, %d errors, %d chunks", totalItems, totalFluids, totalEssentia, totalErrors, chunksSent))

  return true, { total_items = totalItems, total_fluids = totalFluids, total_essentia = totalEssentia, total_errors = totalErrors, batches = batchNum, chunks_sent = chunksSent }
end

-- ---------------------------------------------------------------------
-- Pattern scans: every pattern on the network, read through GTNH 2.9's
-- ME Interface Terminal driver (an Adapter against a block holding an
-- Interface Terminal part) - what the server builds recipe trees from.
-- Skipped without that component. Patterns rarely change, so this runs
-- every PATTERN_SCAN_INTERVAL_SECONDS, after an item scan rather than
-- alongside it, so the two never hold memory at the same time.
--
-- As oc/pattern_dump.lua found on a real network: getInterfaces()
-- snapshots every interface, machine and pattern hatch the terminal
-- lists, and the network changing can't disturb it the way it does
-- allItems(). Calling it gives the next {name, location, patterns},
-- then nil. patterns is keyed by slot from 0; a pattern's inputs and
-- outputs by position from 1, with gaps where a crafting grid is empty.
-- Every pattern's own NBT (`tag`) goes to the server too - see
-- gcm/patterns.py. A crafting pattern reports every size as 0, and the
-- NBT has the real counts; and only the NBT says whether a pattern
-- takes ore-dictionary substitutes, or can stand in for one, which the
-- crafting plan needs to plan the way AE2 does.

local MAX_PATTERN_TAG_BYTES = 8192

-- Fluids and essentia carry an amount, and essentia no item id. id is
-- for the server to find an item in the pattern's NBT.
local function simplify_pattern_stack(stack)
  if stack.amount ~= nil then
    local s = simplify_fluid(stack)
    if stack.id == nil then s.kind = "essentia" end
    return s
  end
  local s = simplify_item(stack)
  s.id = stack.id
  return s
end

local function sorted_keys(t)
  local keys = {}
  for k in pairs(t) do
    if type(k) == "number" then keys[#keys + 1] = k end
  end
  table.sort(keys)
  return keys
end

local function simplify_stacks(stacks)
  local out = {}
  if type(stacks) == "table" then
    for _, k in ipairs(sorted_keys(stacks)) do
      if type(stacks[k]) == "table" then out[#out + 1] = simplify_pattern_stack(stacks[k]) end
    end
  end
  return out
end

local function simplify_pattern(p, slot, provider)
  local inputs, outputs = simplify_stacks(p.inputs), simplify_stacks(p.outputs)
  local tag, tagTooLarge
  if type(p.tag) == "string" then
    if #p.tag <= MAX_PATTERN_TAG_BYTES then
      tag = hex(p.tag)
    else
      tagTooLarge = true
    end
  end
  return {
    provider = provider,
    slot = slot,
    crafting = p.isCraftable and true or false,
    inputs = inputs,
    outputs = outputs,
    tag = tag,
    tag_too_large = tagTooLarge,
  }
end

-- The same start/batch/finish protocol as run_scan(), so the server only
-- replaces its patterns with a scan it got all of. Returns ok,
-- {patterns=, providers=} or an error message.
local function run_pattern_scan(terminal)
  scanStartUptime = computer.uptime()
  set_phase("Patterns: calling patterns/start...")
  local ok, body = post_json("/patterns/start", "{}")
  if not ok then
    return false, "patterns/start failed: " .. tostring(body)
  end
  local started = json_decode(body)
  local token = started and started.scan_token
  if not token then
    return false, "patterns/start response missing a scan_token: " .. tostring(body)
  end

  -- chunk holds patterns as JSON, as the item scan's batches do: a
  -- pattern's tables and hex NBT take far more memory than its JSON,
  -- and each POST waits on the network while the other scripts run.
  local chunk, chunkBytes, chunksSent, errors, total, providers = {}, 0, 0, 0, 0, 0
  local lastError  -- as run_scan()'s
  local rejected = false
  -- Sends chunk's first PATTERN_CHUNK_SIZE patterns, or fewer if they'd
  -- be more than CHUNK_MAX_BYTES.
  local function flush()
    if #chunk == 0 or rejected then return end
    local n = chunk_end(chunk, 1, #chunk, CONFIG.PATTERN_CHUNK_SIZE)
    chunksSent = chunksSent + 1
    set_phase(string.format("Patterns: POSTing chunk %d (%d patterns)...", chunksSent, n))
    local postOk, err, wasRejected = post_scan_chunk("/patterns/batch",
      '{"patterns":[' .. table.concat(chunk, ",", 1, n) .. '],"scan_token":' .. json_encode(token) .. "}")
    if wasRejected then
      rejected = true
    elseif not postOk then
      errors = errors + 1
      lastError = "pattern batch POST failed: " .. tostring(err)
      debug_log(lastError)
    end
    for j = 1, n do chunkBytes = chunkBytes - #chunk[j] end
    table.move(chunk, n + 1, #chunk + n, 1)
    pcall(collectgarbage, "collect")
  end

  set_phase("Patterns: calling getInterfaces()...")
  local listOk, list = pcall(terminal.getInterfaces)
  if listOk then
    local countOk, count = pcall(function() return list.count() end)
    -- Bounded in case the list never returns nil.
    for i = 1, (countOk and tonumber(count) or 100000) + 1 do
      if rejected then break end
      local callOk, info = pcall(list)
      if not callOk then
        errors = errors + 1
        lastError = "pattern list failed after " .. (i - 1) .. " interfaces: " .. tostring(info)
        debug_log(lastError)
        break
      end
      if info == nil then break end
      if type(info.patterns) == "table" then
        local loc = type(info.location) == "table" and info.location or {}
        local provider = { name = info.name, x = loc.x, y = loc.y, z = loc.z, dim = loc.dimId }
        local slots = sorted_keys(info.patterns)
        if #slots > 0 then providers = providers + 1 end
        -- The whole interface is encoded before any of it is sent, so
        -- its raw patterns aren't held through a POST, and each raw one
        -- is let go once it's encoded: they take two to three times the
        -- JSON's memory, and holding both for a Large Molecular
        -- Assembler's few hundred patterns ran a computer out of memory
        -- (a raw 250 is 0.6-3MB, their JSON 0.3-2MB). Lua's emergency
        -- collection gets the freed ones back when it's tight.
        for _, slot in ipairs(slots) do
          local raw = info.patterns[slot]
          info.patterns[slot] = nil
          local encOk, encoded = pcall(json_encode, simplify_pattern(raw, slot, provider))
          raw = nil
          if encOk then
            chunk[#chunk + 1] = encoded
            chunkBytes = chunkBytes + #encoded
            total = total + 1
          else
            errors = errors + 1
            lastError = "pattern in slot " .. tostring(slot) .. " of " .. tostring(info.name)
              .. " couldn't be encoded: " .. tostring(encoded)
            debug_log(lastError)
          end
        end
      end
      info = nil
      while (#chunk >= CONFIG.PATTERN_CHUNK_SIZE or chunkBytes >= CONFIG.CHUNK_MAX_BYTES)
          and not rejected do
        flush()
      end
      -- Long runs of empty interfaces never reach a POST, the usual
      -- place this thread lets the others run.
      if i % 50 == 0 then os.sleep(0) end
    end
    list = nil
  else
    errors = errors + 1
    lastError = "getInterfaces() failed: " .. tostring(list)
    debug_log(lastError)
  end
  while #chunk > 0 and not rejected do flush() end

  if rejected then
    return false, "pattern scan rejected by server (stale_scan_token)"
  end
  set_phase("Patterns: calling patterns/finish...")
  local finishOk, finishBody = post_json("/patterns/finish",
    json_encode({ scan_token = token, chunks_sent = chunksSent, total_errors = errors, last_error = lastError }))
  if not finishOk then
    return false, "patterns/finish failed: " .. tostring(finishBody)
  end
  local finished = json_decode(finishBody)
  if finished and finished.ok == false then
    return false, "patterns/finish refused: " .. tostring(finished.error)
  end
  if finished and finished.rejected == true then
    return false, "pattern scan discarded by server: " .. tostring(finished.reason)
  end
  if errors > 0 then
    return false, errors .. " error(s) during the pattern scan"
  end
  debug_log(string.format("pattern scan OK - %d patterns from %d providers, %d chunks", total, providers, chunksSent))
  return true, { patterns = total, providers = providers }
end

local lastPatternScan = nil

-- After an item scan: a pattern scan, if one's due and there's a
-- terminal to read. A failed one is tried again after the next item
-- scan. Its errors are only logged - they mustn't stop the item scans.
local function maybe_scan_patterns()
  local interval = CONFIG.PATTERN_SCAN_INTERVAL_SECONDS or 0
  if interval <= 0 then return end
  if lastPatternScan and computer.uptime() - lastPatternScan < interval then return end
  local terminal = find_interface_terminal()
  if not terminal then return end
  local startedAt = computer.uptime()
  local ok, okOrErr, result = pcall(run_pattern_scan, terminal)
  if not ok then
    debug_log("pattern scan crashed: " .. tostring(okOrErr))
  elseif not okOrErr then
    debug_log("pattern scan failed: " .. tostring(result))
  else
    lastPatternScan = startedAt
  end
  pcall(collectgarbage, "collect")
end


local function draw_status(lastResult, lastError, nextScanIn)
  term.clear()
  term.setCursor(1, 1)
  print("=== Network Browser ===")
  print("Last scan:    " .. uptime_text() .. " after boot")
  if lastError then
    print("Last result:  FAILED - " .. tostring(lastError))
  elseif lastResult then
    print(string.format("Last result:  %d items, %d fluids, %d essentia, %d batch errors, %d batches",
      lastResult.total_items, lastResult.total_fluids or 0, lastResult.total_essentia or 0,
      lastResult.total_errors, lastResult.batches))
  else
    print("Last result:  (scanning...)")
  end
  print("Free memory:  " .. tostring(safe_free_memory()))
  print("")
  print("Next scan in " .. tostring(nextScanIn) .. "s. 'rc network_browser stop' to stop.")
end

local running = false

-- Sleeps in short increments rather than one long os.sleep(), so
-- stop() (which just flips `running`) takes effect within a few
-- seconds instead of potentially waiting out the entire interval -
-- see the comment at this function's call site for why that matters
-- much more here than in the other two scripts.
-- How a watched item is matched against what AE2 returns: its id plus
-- damage, so "gregtech:gt.metaitem.01" damage 11028 isn't confused with
-- every other material sharing that id. Damage may arrive as a float
-- from one side and an integer from the other.
local function watch_key(name, damage)
  local d = damage and math.tointeger(damage) or damage
  return tostring(name) .. "|" .. tostring(d)
end

-- Between full scans: asks the server which items have a stock rule on
-- them (an alert or a keep-in-stock target), looks up just those, and
-- reports what it found - so a rule reacts within WATCH_INTERVAL_SECONDS
-- instead of waiting up to SCAN_INTERVAL_SECONDS for the next full scan.
--
-- It's the same getItemsInNetworkById() call a full scan makes, on a
-- short list. The call takes ids without damage, so one GT material
-- brings back every stack sharing its id (hundreds, for gt.metaitem.01).
-- Rules on materials under a few such ids, asked for in one call, would
-- bring back several times what a full-scan batch does - so each call
-- asks for WATCH_BATCH_SIZE ids, one by default. Only the watched
-- stacks are kept. Returns ok, items-found-or-error.
local function run_watch(me)
  local started = computer.uptime()
  local ok, body = http.request_with_timeout(CONFIG.URL .. "/watch", nil, {
    ["X-API-Key"] = CONFIG.API_KEY,
  }, CONFIG.HTTP_TIMEOUT_SECONDS)
  if not ok then
    return false, "watch list request failed: " .. tostring(body)
  end
  local watch = json_decode(body)
  if type(watch) ~= "table" or type(watch.items) ~= "table" or type(watch.fluids) ~= "table" then
    return false, "watch list unreadable: " .. tostring(body)
  end

  local wanted, ids, seen = {}, {}, {}
  for _, entry in ipairs(watch.items) do
    wanted[watch_key(entry.name, entry.damage)] = true
    if not seen[entry.name] then
      seen[entry.name] = true
      ids[#ids + 1] = entry.name
    end
  end
  local wantedFluids = {}
  for _, name in ipairs(watch.fluids) do wantedFluids[name] = true end
  -- Only from servers that know about essentia, and only checked (so
  -- only reported as checked) with Thaumic Energistics there to ask.
  local checkedEssentia = me.getEssentiaInNetwork and type(watch.essentia) == "table" and watch.essentia or nil
  local watchEssentia = checkedEssentia or {}
  local wantedEssentia = {}
  for _, name in ipairs(watchEssentia) do wantedEssentia[name] = true end
  if #ids == 0 and #watch.fluids == 0 and #watchEssentia == 0 then
    return true, 0  -- no rules: nothing to check
  end

  local found = {}
  for first = 1, #ids, CONFIG.WATCH_BATCH_SIZE do
    local batch = {}
    for i = first, math.min(first + CONFIG.WATCH_BATCH_SIZE - 1, #ids) do batch[#batch + 1] = ids[i] end
    local callStart = computer.uptime()
    local callOk, result, reason = pcall(me.getItemsInNetworkById, batch)
    if not callOk then
      return false, "getItemsInNetworkById() failed: " .. tostring(result)
    end
    if type(result) ~= "table" then return false, not_a_list(result, reason) end
    -- For judging what this costs on a real network: the call blocks
    -- the computer, and an id shared by many items returns all of them.
    debug_log(string.format("watch: %d ids -> %d stacks in %.2fs (mem=%s)", #batch, #result,
      computer.uptime() - callStart, free_memory_text()))
    for j = 1, #result do
      local stack = result[j]
      if wanted[watch_key(stack.name, stack.damage)] then
        found[#found + 1] = simplify_item(stack)
      end
    end
    result = nil
    pcall(collectgarbage, "collect")
  end

  if #watch.fluids > 0 and me.getFluidsInNetwork then
    local fluidOk, fluids = pcall(me.getFluidsInNetwork)
    if not fluidOk then
      return false, "getFluidsInNetwork() failed: " .. tostring(fluids)
    end
    for j = 1, #fluids do
      if wantedFluids[fluids[j].name] then
        found[#found + 1] = simplify_fluid(fluids[j])
      end
    end
  end

  if #watchEssentia > 0 then
    local essentiaOk, essentia = pcall(me.getEssentiaInNetwork)
    if not essentiaOk then
      return false, "getEssentiaInNetwork() failed: " .. tostring(essentia)
    end
    for _, stack in ipairs(essentia or {}) do
      if wantedEssentia[stack.name] then
        found[#found + 1] = simplify_essentia(stack)
      end
    end
  end

  -- checked: exactly what was looked up, so the server only replaces
  -- those items - a rule added since /watch answered waits for next time.
  local sendOk, postOk, reply = pcall(function()
    return post_json("/levels", json_encode({
      checked = { items = watch.items, fluids = watch.fluids, essentia = checkedEssentia },
      items = found,
      elapsed = computer.uptime() - started,
      watch_interval_seconds = CONFIG.WATCH_INTERVAL_SECONDS,
    }))
  end)
  if not sendOk then
    return false, "couldn't send levels: " .. tostring(postOk)
  end
  if not postOk then
    return false, "levels POST failed: " .. tostring(reply)
  end
  local decoded = json_decode(reply)
  if decoded and decoded.ok == false then
    return false, "server refused levels: " .. tostring(decoded.error)
  end
  return true, #found
end

local function sleep_while_running(totalSeconds)
  local checkInterval = 5
  local remaining = totalSeconds
  while remaining > 0 and running do
    os.sleep(math.min(checkInterval, remaining))
    remaining = remaining - checkInterval
  end
end

-- The wait between full scans, in sleep_while_running()'s short slices,
-- checking the watched items every WATCH_INTERVAL_SECONDS on the way. A
-- failed check is only logged: the next one, or the next full scan,
-- catches up.
local function wait_and_watch(me, totalSeconds)
  local interval = CONFIG.WATCH_INTERVAL_SECONDS or 0
  if interval <= 0 or interval >= totalSeconds then
    sleep_while_running(totalSeconds)
    return
  end
  local deadline = computer.uptime() + totalSeconds
  while running do
    local untilScan = deadline - computer.uptime()
    if untilScan <= 0 then return end
    -- No check right before a full scan: that scan covers the items.
    if untilScan <= interval then
      sleep_while_running(untilScan)
      return
    end
    sleep_while_running(interval)
    if not running then return end
    local ok, result = run_watch(me)
    if ok then
      debug_log("watch: reported " .. tostring(result) .. " watched items")
    else
      debug_log("watch: " .. tostring(result))
    end
  end
end

-- Full scans, with the watched-item checks in between, until stopped.
local function scan_forever(me)
  while running do
    -- No placeholder screen here - run_scan()'s own set_phase() draws
    -- the live "Calling scan/start..." state almost immediately, so a
    -- separate static "Scanning..." print would just flash and vanish.
    local ok, result = run_scan(me)

    if CONFIG.SHOW_STATUS then
      -- Deliberately NOT "ok and X or Y" here - that idiom breaks when
      -- the intended true-branch value is itself falsy, which nil is.
      -- (That's exactly what caused a SUCCESSFUL scan to print "FAILED"
      -- with the raw success table's address - lastError inherited the
      -- success result instead of nil, since "ok and nil" is always nil
      -- regardless of ok, and "nil or result" always falls through.)
      if ok then
        draw_status(result, nil, CONFIG.SCAN_INTERVAL_SECONDS)
      else
        draw_status(nil, result, CONFIG.SCAN_INTERVAL_SECONDS)
      end
    end

    -- stop() may have been called WHILE that scan was running - honor
    -- it now, before starting another wait/scan, rather than trying to
    -- interrupt a scan already in flight (which would need per-batch
    -- flag-checking deep inside run_scan(), and would risk leaving the
    -- server's in_progress flag stuck at true forever since scan/finish
    -- would never get called).
    if not running then break end
    maybe_scan_patterns()
    if not running then break end

    -- A single os.sleep(SCAN_INTERVAL_SECONDS) here would mean stop()
    -- could silently take up to the full default interval to actually
    -- take effect, if called right after a scan just finished - a real,
    -- noticeable problem at this scale (unlike craft_monitor's 5s or
    -- power_monitor's 60s, where the same approach would be an
    -- unnoticeable delay). Sleeping in short increments and re-checking
    -- `running` between each means `rc network_browser stop` takes
    -- effect within a few seconds instead.
    wait_and_watch(me, CONFIG.SCAN_INTERVAL_SECONDS)
  end
end

-- Builds the crash report while the error is still on the stack. Memory
-- may be what ran out, so collect first, and fall back to the bare
-- message if even the traceback can't be built.
local function crash_report(err)
  pcall(collectgarbage, "collect")
  local traceback = type(debug) == "table" and debug.traceback
  local ok, trace = pcall(traceback or tostring, tostring(err), 2)
  return ok and trace or tostring(err)
end

-- Tells the server, so the page says the scanner crashed instead of a
-- scan looking stuck. Best effort: the debug log has it either way.
local function report_crash(report)
  pcall(function()
    post_json("/crashed", json_encode({
      error = report:match("^[^\n]*"),
      phase = currentPhase,
      free_memory = safe_free_memory(),
    }))
  end)
end

-- Only problems are printed: this runs after boot has drawn the shell
-- prompt, so a line printed here lands where the shell thinks its cursor
-- is, and the next command gets typed over it.
local function service_loop()
  local me = find_me_component()
  if not me then
    print("[network_browser] No me_controller / me_interface found. Check Adapter placement.")
    running = false
    return
  end
  if not me.getItemsInNetworkById then
    print("[network_browser] No getItemsInNetworkById() method on this component.")
    running = false
    return
  end
  if not component.isAvailable("internet") then
    print("[network_browser] No Internet Card installed.")
    running = false
    return
  end

  -- An error that escapes scan_forever() (running out of memory, most
  -- likely - the three scripts share one computer's) would otherwise kill
  -- this thread silently: the message goes to a screen other scripts keep
  -- clearing, `rc network_browser status` still says running, and the
  -- server is left with a scan that never finishes. Instead it's written
  -- to the debug log and the server, and scanning starts over.
  while running do
    local ok, report = xpcall(scan_forever, crash_report, me)
    if not ok then
      debug_log(string.format("CRASHED during \"%s\" (mem=%s): %s",
        currentPhase, free_memory_text(), tostring(report)))
      report_crash(tostring(report))
      scanStartUptime = nil
      sleep_while_running(CONFIG.CRASH_RESTART_SECONDS)
    end
  end
end

-- rc calls these as plain global functions (no local scope - loaded in
-- a sandboxed environment per OC's own rc documentation) - NOT a
-- returned table the way OpenOS library modules normally work. The rc
-- system doesn't wait for start() to finish or care what it returns, so
-- start() has to hand the actual work off to its own thread and return
-- quickly - a bare while-true loop directly in start() would hang
-- `rc network_browser start` itself forever, since the function call
-- would never return control back to the caller.
local worker = nil

-- Whether the loop's thread is alive: false after stop(), and also after
-- it died of an error (running stays true then). gcm_agent reports it.
function is_running()
  return worker ~= nil and worker:status() ~= "dead"
end

function start()
  if is_running() then
    print("[network_browser] Already running.")
    return
  end
  running = true
  stopped_on_purpose = false
  worker = thread.create(service_loop)
  worker:detach()
end

-- Optional per OC's rc docs, but defined here so `rc network_browser
-- restart` gets its default stop-then-start behavior for free. Just
-- flips a flag the loop itself checks - not a thread kill, matching the
-- lesson already learned elsewhere in this project about being cautious
-- with anything thread-lifecycle-related.
-- stopped_on_purpose (a global, so in rc.loaded[name]) tells gcm_agent
-- not to restart it.
function stop()
  print("[network_browser] " .. (is_running() and "Stopping." or "Not running."))
  running = false
  stopped_on_purpose = true
end

function status()
  print("[network_browser] " .. (is_running() and "running" or "stopped"))
end
