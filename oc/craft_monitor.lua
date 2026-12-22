--[[
  GTNH Craft Monitor - OpenComputers side
  ----------------------------------------
  Polls an ME Controller / ME Interface (via Adapter) for crafting CPU
  status and POSTs it to a small web server outside the game, using an
  Internet Card.

  CORRECTED API NOTE:
  GTNH's AE2<->OpenComputers bridge does NOT expose getCraftingCPUs().
  The real method (confirmed from GTNewHorizons/OpenComputers source,
  li/cil/oc/integration/appeng/NetworkControl.scala) is:

    me.getCpus() -> array of {
      name         = string,
      storage      = number,
      coprocessors = number,
      busy         = boolean,
      cpu          = <proxy object>,  -- has its own methods, below
    }

  Each row's `cpu` proxy supports:
    cpu.isActive()      -> boolean
    cpu.isBusy()         -> boolean
    cpu.activeItems()    -> list of item stacks currently being crafted
    cpu.pendingItems()   -> list of item stacks still waiting to be crafted
    cpu.storedItems()    -> list of item stacks already produced/stored
    cpu.finalOutput()    -> item stack of the end product (requires a
                             Crafting Monitor tile in that CPU cluster;
                             returns nil/error if there isn't one)
    cpu.cancel()          -> cancels the job

  Item stack tables include (at least) `label`, `name`, `size`,
  `isCraftable` per the same source.

  Progress is computed server-side (server/gcm/progress.py) from the
  active/pending lists sent here - this script doesn't derive it.

  REQUIREMENTS (in-game):
    - Adapter block touching your ME Controller (or an ME Interface).
    - Internet Card in the computer.
    - enableHttp and enableHttpHeaders on in the Minecraft server's
      OpenComputers.cfg, and your monitor's host not in its internet
      blacklist (which has every local address by default) or left out
      of a non-empty whitelist. This is a server-admin setting, not
      something fixable from Lua.

  SETUP:
    1. Edit the CONFIG block below (URL, API_KEY, interval).
    2. Copy this file to /etc/rc.d/craft_monitor.lua.
    3. Optionally run once with DEBUG_DUMP = true to sanity-check the
       raw structure your build actually returns before trusting the
       parsed item lists.

  Deployed as an OpenOS rc service. Manage it with:
    rc craft_monitor start    - start now, this boot only (starts BOTH
                                 the main status loop and the craft-
                                 request polling loop)
    rc craft_monitor stop     - stop both loops (flags they check; the
                                 request loop's own in-flight requests
                                 are unaffected, same limitation as before)
    rc craft_monitor enable   - also auto-start on every future boot
    rc craft_monitor status   - is it currently running
--]]

local component = require("component")
local computer = require("computer")
local serialization = require("serialization")
local term = require("term")
local thread = require("thread")

-- config.lua is NOT require()'d relative to this script's own
-- directory - this script lives in /etc/rc.d/, and whether OpenOS's
-- require() directory search still finds files alongside a script
-- loaded through rc's own sandboxed loader (rather than run directly)
-- isn't something that could be confirmed without a real OC environment
-- to test against. dofile() with an absolute path sidesteps the
-- question entirely. Update CONFIG_PATH if your file lives
-- somewhere other than /home/.
local CONFIG_PATH = "/home/config.lua"
local configOk, config = pcall(dofile, CONFIG_PATH)
if not configOk then
  print("[craft_monitor] Could not load " .. CONFIG_PATH .. " - make sure")
  print("  it exists at that path (edit CONFIG_PATH near the top of this")
  print("  script if you keep it somewhere else). Error: " .. tostring(config))
  return
end

-- Real libraries, not dofile()'d by absolute path like config.lua
-- above - see json.lua's own header for why require() is reliable here
-- specifically (an absolute package.path entry, /usr/lib/?.lua, not the
-- directory-relative search that's uncertain under rc) even though
-- dofile() is still used for config.lua. Deploy both to /usr/lib/ for
-- this to find them.
local jsonOk, json = pcall(require, "json")
if not jsonOk then
  print("[craft_monitor] Could not require(\"json\") - make sure json.lua is")
  print("  deployed to /usr/lib/json.lua. Error: " .. tostring(json))
  return
end
local json_encode = json.json_encode
local json_decode = json.json_decode

local httpOk, http = pcall(require, "http")
if not httpOk then
  print("[craft_monitor] Could not require(\"http\") - make sure http.lua is")
  print("  deployed to /usr/lib/http.lua. Error: " .. tostring(http))
  return
end

-- ===================== CONFIG =====================
local CONFIG = {
  URL          = config.SERVER_URL .. "/api/crafts",
  API_KEY      = config.API_KEY,
  POLL_SECONDS = 5,                 -- how often to poll + POST
  WATCH_SECONDS = 1,                -- between those, how often to look at
                                     -- busy CPUs' pending/active items, so a
                                     -- job's end is judged from a snapshot
                                     -- this old rather than POLL_SECONDS
                                     -- old (0 = don't look in between)
  DEBUG_DUMP   = false,             -- true = print raw structure once and exit
  DEBUG_CPU_FILTER = nil,           -- e.g. "W01" - only dump this one CPU when
                                     -- DEBUG_DUMP is true (nil = dump all)
  VERBOSE      = false,             -- true = print a line per CPU every cycle
                                     -- (this is what was making things slow -
                                     -- default is a compact status screen instead)
  COMPONENT    = nil,               -- "me_controller" / "me_interface" / nil = auto
  SHOW_STATUS  = false,             -- set to true if you want the live
                                     -- status screen back - every
                                     -- screen-owning script calls
                                     -- term.clear() on its own poll
                                     -- cycle, so more than one drawing to one
                                     -- terminal fight each other and flicker.
                                     -- Only one should draw at a time.
  HTTP_TIMEOUT_SECONDS = 20,        -- see http.lua's
                                     -- request_with_timeout - gives up on
                                     -- a POST/GET once nothing has come
                                     -- back for this long

  CRAFT_API_URL = config.SERVER_URL .. "/api/craft",  -- base for
                                     -- /requests/pending, /requests/<id>/result
  WATCH_REQUEST_OUTCOMES = true,    -- after a craft request is accepted,
                                     -- keep its CraftingStatus and report
                                     -- whether its job finished or was
                                     -- cancelled (isDone()/isCanceled())
  KIT_SCAN_SECONDS = 600,           -- how often to look for kit slots
                                     -- (multiblock kits as one job: see
                                     -- docs/in-game.md)
  CRAFT_REQUEST_POLL_SECONDS = 1.5,  -- separate, much faster loop than the
                                      -- main status poll above - request()
                                      -- itself returns near-instantly, the
                                      -- slow part (if any) happens inside
                                      -- AE2's own background computation,
                                      -- not in anything this loop blocks on
}

-- Overrides from the craft_monitor table in config.lua, so local settings
-- survive `gcm update` replacing this file.
for key, value in pairs(config.craft_monitor or {}) do
  CONFIG[key] = value
end
-- ====================================================

-- Shared by both loops below (the main status loop and the separate
-- craft-request loop) - a single flag both check, so stop() halts both
-- with one assignment rather than needing per-loop state.
local running = false

local function find_me_component()
  if CONFIG.COMPONENT and component.isAvailable(CONFIG.COMPONENT) then
    return component[CONFIG.COMPONENT], CONFIG.COMPONENT
  end
  for _, name in ipairs({"me_controller", "me_interface"}) do
    if component.isAvailable(name) then
      return component[name], name
    end
  end
  return nil, nil
end

-- is_array()/json_encode() now come from json.lua, loaded near
-- the top of this file - see that file's own header for the encoder's
-- array-detection reasoning (an empty table counts as an array [] by
-- default, not {} - otherwise empty item lists, a common valid case,
-- would break array-only consumers like the webpage's .map() calls).

-- AE2's item stack tables give `name` as "modid:internalname" (per GTNH's
-- documented OC item spec, e.g. "gregtech:gt.metaitem.01"). We split that
-- apart so it lines up with NESQL's separate mod_id/internal_name columns,
-- which together with damage form the icon lookup key server-side.
local function split_mod_name(fullname)
  if not fullname then return nil, nil end
  local colon = fullname:find(":", 1, true)
  if not colon then return nil, fullname end
  return fullname:sub(1, colon - 1), fullname:sub(colon + 1)
end

local function simplify_items(list)
  local out = {}
  for _, it in ipairs(list or {}) do
    local mod, internal = split_mod_name(it.name)
    out[#out + 1] = {
      name = it.label or it.name or "?",
      size = it.size or 0,
      mod = mod,
      internal = internal,
      damage = it.damage,
    }
  end
  return out
end

-- Between full reports: watched holds the latest look at each busy
-- CPU's job, and ended the last look at each job that ended since the
-- last report that reached the server. That look goes out with the
-- CPU's idle report as last_busy - the server judges whether the job
-- finished from how much it had left, and a snapshot from up to
-- POLL_SECONDS earlier makes a quick job that finished look cut short.
-- Each look's pending and active lists are kept as JSON, about a third
-- the size of the tables: on a big craft they're thousands of stacks,
-- held the whole time it runs, in memory the other scripts share.
local watched, ended = {}, {}

-- Multiblock kit slots as the craft-request loop last found them (see
-- "Multiblock kits as one job" below): { {me, address, slot} }, and
-- when it looked - nil until it has. The report says how many.
local kitSlots = {}
local kitSlotsLookedAt = nil

-- Whether this OpenComputers' request() can ignore missing ingredients
-- and use lite crafting (see note_request_options()): nil until a
-- craftable has been looked at. The report says so once it's known.
local requestOptions = nil

-- A CPU's storage or coprocessors: a number within +-2^53, or 0. NaN
-- (which fails both comparisons) would break table.sort's comparison
-- below, and a float past 2^63 has no integer for size_label's %d.
local function cpu_size(v)
  if type(v) == "number" and v > -2^53 and v < 2^53 then return v end
  return 0
end

-- A storage size as a CPU's name shows it: whole KB, or MB/GB when it's
-- an exact number of them (69632 -> "68k", 1048576 -> "1M").
local function size_label(storage)
  local n, units = math.floor(cpu_size(storage) / 1024), { "k", "M", "G" }
  local u = 1
  while u < #units and n >= 1024 and n % 1024 == 0 do
    n, u = n // 1024, u + 1
  end
  return string.format("%d%s", n, units[u])
end

-- getCpus(), with a name of its own for each CPU. AE2 gives a CPU nobody
-- has named an empty name, and lets two CPUs share one, either of which
-- would make several CPUs the same one here and on the page (cancelling,
-- pinning, its ingredients). Such a CPU gets a made-up name, flagged
-- auto_named: its storage, after the shared name if there is one, then
-- its number among the CPUs with that same name and size - "68k #1",
-- "Main 64k #2" - more coprocessors first, then the list's order. Every
-- CPU sharing a name gets one, so none keeps the plain name just by
-- being listed first. So a CPU of another size or name can't take a
-- CPU's name or shift its number; only CPUs of the same name and size can
-- swap, since the list's own order is arbitrary (AE2 keeps its CPUs in a
-- HashSet of objects without a hashCode), and that can happen whenever AE2
-- rebuilds it: a restart, or any CPU added or removed (the set can
-- resize). A name a CPU is really called is skipped. The server
-- (routes/crafts.py name_cpus) does the same, so keep them alike.
local function get_cpus(me)
  local ok, cpus = pcall(me.getCpus)
  if ok and type(cpus) == "table" then
    local count, taken, groups = {}, {}, {}
    for _, row in ipairs(cpus) do
      if type(row.name) ~= "string" or row.name == "" then
        row.name = nil
      else
        count[row.name] = (count[row.name] or 0) + 1
      end
    end
    for i, row in ipairs(cpus) do
      local base
      if not row.name then
        base = size_label(row.storage)
      elseif count[row.name] > 1 then
        base = row.name .. " " .. size_label(row.storage)
      else
        taken[row.name] = true
      end
      if base then
        groups[base] = groups[base] or {}
        table.insert(groups[base], { row = row, pos = i })
      end
    end
    for base, group in pairs(groups) do
      table.sort(group, function(a, b)
        local sa, sb = cpu_size(a.row.storage), cpu_size(b.row.storage)
        if sa ~= sb then return sa > sb end
        local ca, cb = cpu_size(a.row.coprocessors), cpu_size(b.row.coprocessors)
        if ca ~= cb then return ca > cb end
        return a.pos < b.pos
      end)
      local n = 0
      for _, g in ipairs(group) do
        repeat n = n + 1 until not taken[base .. " #" .. n]
        g.row.name, g.row.auto_named = base .. " #" .. n, true
      end
    end
  end
  return ok, cpus
end

-- Returns true when a watched job has ended, so the caller can report
-- it right away.
local function watch_cpus(me)
  local ok, cpus = get_cpus(me)
  if not ok then return false end
  local now = computer.uptime()
  local anyEnded = false
  for _, row in ipairs(cpus) do
    local name = row.name
    if row.busy then
      if row.cpu then
        -- storedItems() skipped: progress ignores it, and it's the
        -- biggest list.
        local okP, pending = pcall(row.cpu.pendingItems)
        local okA, active = pcall(row.cpu.activeItems)
        if okP and okA then
          local encOk, pendingJson, activeJson = pcall(function()
            return json_encode(simplify_items(pending)), json_encode(simplify_items(active))
          end)
          if encOk then
            watched[name] = { pending = pendingJson, active = activeJson, at = now }
          end
        end
      end
    elseif watched[name] then
      ended[name] = watched[name]
      watched[name] = nil
      anyEnded = true
    end
  end
  return anyEnded
end

-- Returns each CPU's job as JSON, the read errors, an error if a job
-- couldn't be encoded (then no jobs), and how many CPUs are busy.
local function extract_jobs(raw_cpus)
  local jobs, busy = {}, 0
  local now = computer.uptime()
  local errors = {}  -- collected, not printed immediately - see VERBOSE below
  for idx, row in ipairs(raw_cpus or {}) do
    local active, pending, stored = {}, {}, {}
    -- Idle CPUs are skipped: each of these calls waits a server tick and
    -- blocks the whole computer, shell included, and an idle CPU has no
    -- job to describe. The server falls back to what it saw while the
    -- job ran when a CPU goes idle without a final_output.
    if not row.cpu then
      errors[#errors+1] = "CPU " .. idx .. " has no 'cpu' proxy field at all."
    elseif row.busy then
      local ok1, a = pcall(row.cpu.activeItems)
      if ok1 then active = a else errors[#errors+1] = "CPU " .. idx .. " activeItems(): " .. tostring(a) end
      local ok2, p = pcall(row.cpu.pendingItems)
      if ok2 then pending = p else errors[#errors+1] = "CPU " .. idx .. " pendingItems(): " .. tostring(p) end
      local ok3, s = pcall(row.cpu.storedItems)
      if ok3 then stored = s else errors[#errors+1] = "CPU " .. idx .. " storedItems(): " .. tostring(s) end
    end

    -- finalOutput() needs an AE2 Crafting Monitor tile physically present
    -- in that CPU's multiblock cluster - if there isn't one, this errors
    -- or returns nil, and we just omit final_output for that CPU.
    local finalName, finalMod, finalInternal, finalDamage = nil, nil, nil, nil
    if row.cpu and row.busy then
      local okf, finalStack = pcall(row.cpu.finalOutput)
      if okf and finalStack then
        finalName = finalStack.label or finalStack.name
        finalMod, finalInternal = split_mod_name(finalStack.name)
        finalDamage = finalStack.damage
      end
    end

    local name = row.name
    local seen
    if row.busy then
      busy = busy + 1
      ended[name] = nil
    else
      -- A job that ended since the last watch tick is still in watched.
      ended[name] = ended[name] or watched[name]
      watched[name] = nil
      seen = ended[name]
    end

    if CONFIG.VERBOSE then
      print(string.format("[craft_monitor] CPU %d '%s': busy=%s active=%d pending=%d stored=%d",
        idx, tostring(row.name), tostring(row.busy), #active, #pending, #stored))
    end

    -- Each CPU's job goes to JSON as soon as it's read, and its lists
    -- are let go before the next CPU's are read: the whole report as
    -- tables, on a few big crafts, was megabytes.
    local encOk, job = pcall(json_encode, {
      name             = name,
      auto_named       = row.auto_named,
      busy             = row.busy and true or false,
      storage          = row.storage,
      coprocessors     = row.coprocessors,
      final_output          = finalName,
      final_output_mod      = finalMod,
      final_output_internal = finalInternal,
      final_output_damage   = finalDamage,
      active  = simplify_items(active),
      pending = simplify_items(pending),
      stored  = simplify_items(stored),
    })
    active, pending, stored = nil, nil, nil
    if not encOk then
      return nil, errors, "json_encode failed: " .. tostring(job)
    end
    if seen then
      -- last_busy's lists are JSON already (see watched): spliced in
      -- before the object's closing brace.
      job = job:sub(1, -2) .. ',"last_busy":{"pending":' .. seen.pending .. ',"active":' .. seen.active
        .. ',"age":' .. json_encode(now - seen.at) .. "}}"
    end
    jobs[#jobs + 1] = job
  end
  return jobs, errors, nil, busy
end

-- source: the ME component's type; jobs: extract_jobs()'s JSON strings,
-- emptied once they're in the body.
local function post_report(source, jobs)
  -- CONFIRMED root cause of every "stuck" service this whole
  -- investigation chased: json_encode() was called completely
  -- unprotected - no pcall - anywhere it was used to build a POST body.
  -- On the rare payload that's too large for available memory ("not
  -- enough memory for buffer allocation"), the resulting error
  -- propagated straight up, uncaught, out of a DETACHED thread
  -- (service_loop runs inside thread.create():detach()). An uncaught
  -- error in a detached thread just kills it silently - under the old
  -- start_monitors.lua launch model there was nothing to catch or
  -- report that, so the service just stopped dead with zero
  -- explanation. rc happening to log uncaught exceptions to
  -- /tmp/event.log is what actually surfaced this.
  local encodeOk, body = pcall(function()
    -- poll_seconds: the server waits longer before calling the report
    -- stale when this is set higher than usual.
    -- kit_slots: how many multiblock kits can be requested as one job
    -- at a time; left out until the request loop has looked.
    -- kit_fluids: this script writes fluids into a kit pattern too (a
    -- batch's, as one job).
    local kits = kitSlotsLookedAt and (',"kit_slots":' .. #kitSlots .. ',"kit_fluids":true') or ""
    -- request_options: whether a request can ignore missing ingredients
    -- or use lite crafting; left out until that's known.
    local options = requestOptions ~= nil and (',"request_options":' .. tostring(requestOptions)) or ""
    return '{"source":' .. json_encode(source) .. ',"poll_seconds":' .. json_encode(CONFIG.POLL_SECONDS)
      .. kits .. options
      .. ',"jobs":[' .. table.concat(jobs, ",") .. "]}"
  end)
  -- Emptied rather than left to the caller: it's the body's size again,
  -- and the request below waits on the network, which is when the other
  -- scripts run and allocate.
  for i = #jobs, 1, -1 do jobs[i] = nil end
  if not encodeOk then
    return false, "json_encode failed: " .. tostring(body)
  end
  return http.request_with_timeout(CONFIG.URL, body, {
    ["Content-Type"] = "application/json",
    ["X-API-Key"] = CONFIG.API_KEY,
  }, CONFIG.HTTP_TIMEOUT_SECONDS)
end

-- Sends a raw dump to the server as plain text instead of printing to
-- the OC terminal - the default screen/GPU setup has essentially no
-- scrollback, so anything longer than a screenful just gets clipped
-- with no way to review it. The server exposes this back at GET
-- /api/debug so you can just open it in a normal browser.
local function post_debug(tag, text)
  local debugUrl = CONFIG.URL:gsub("/api/crafts$", "/api/debug")
  local encodeOk, body = pcall(json_encode, {tag = tag, dump = text})
  if not encodeOk then
    print("[craft_monitor] debug POST '" .. tag .. "': FAILED - json_encode failed: " .. tostring(body))
    return
  end
  local ok, result = http.request_with_timeout(debugUrl, body, {
    ["Content-Type"] = "application/json",
    ["X-API-Key"] = CONFIG.API_KEY,
  }, CONFIG.HTTP_TIMEOUT_SECONDS)
  print("[craft_monitor] debug POST '" .. tag .. "': " .. (ok and "OK" or ("FAILED - " .. tostring(result))))
end

-- json_decode() now comes from json.lua, loaded near the top
-- of this file - the craft-request loop below needs to read a list of
-- pending requests the server hands it, the first place in this
-- project that ever needed to PARSE JSON back rather than just send it.

-- ---------------------------------------------------------------------
-- Craft requests: a separate, much faster thread than the main status
-- loop, handling getCraftable() -> .request() -> CraftingStatus.
--
-- KEY TIMING FACT, confirmed through real testing (not assumed): once a
-- request is accepted, isDone() on the returned handle does NOT
-- reliably become true - per the actual AE2/OC source, it only tracks a
-- "link" that's set on SUCCESS, so a request that's REJECTED (missing
-- resources) leaves isDone() false FOREVER. The real signal is
-- isComputing() becoming false: at that point, hasFailed() tells you
-- whether it was accepted or rejected. If accepted, the target CPU
-- flips busy=true at essentially the same moment (confirmed via a live
-- Robot Arm (UHV) test) - that's the point the request is reported
-- accepted. After that the same handle's isDone()/isCanceled() say how
-- the job itself ended (see request_outcome()), which the server uses
-- instead of judging the end from the job's last status samples.

local function craft_get_json(path)
  local url = CONFIG.CRAFT_API_URL .. path
  local ok, result = http.request_with_timeout(url, nil, { ["X-API-Key"] = CONFIG.API_KEY }, CONFIG.HTTP_TIMEOUT_SECONDS)
  if not ok then return nil, tostring(result) end
  local decoded, err = json_decode(result)
  if not decoded then return nil, "JSON decode failed: " .. tostring(err) end
  return decoded, nil
end

local function craft_post_json(path, payload)
  local url = CONFIG.CRAFT_API_URL .. path
  local encodeOk, body = pcall(json_encode, payload)
  if not encodeOk then
    return false, "json_encode failed: " .. tostring(body)
  end
  return http.request_with_timeout(url, body, {
    ["Content-Type"] = "application/json",
    ["X-API-Key"] = CONFIG.API_KEY,
  }, CONFIG.HTTP_TIMEOUT_SECONDS)
end

-- Same encoding as network_browser.lua uses to send NBT tags, so a tag
-- read here compares equal to the one the server got from the scan.
local function hex(bytes)
  return (bytes:gsub(".", function(c) return string.format("%02x", c:byte()) end))
end

local function stack_tag_hex(stack)
  if stack and type(stack.tag) == "string" then return hex(stack.tag) end
  return nil
end

local function unhex(text)
  return (text:gsub("..", function(pair) return string.char(tonumber(pair, 16)) end))
end

-- The pattern that makes exactly the requested stack, via getCraftable()
-- (OpenComputers 1.12.47+): AE2 finds the stack in the network's list,
-- craftable-only entries included, matching name, damage and NBT
-- exactly - so each material's "Huge Turbine" is its own pattern. The
-- NBT is the scan's (reqData.tag): the same compressed bytes OC gave
-- network_browser.lua, which getCraftable() reads back the same way.
-- Fluids go by their Forge name (internal). Returns the craftable, or
-- nil and why not.
local function find_craftable(me, reqData)
  local detail, stackType
  if reqData.kind == "fluid" then
    detail, stackType = { name = reqData.internal }, "fluid"
  else
    if reqData.variant and not reqData.tag then
      return nil, "this item's NBT isn't known yet - wait for the next network scan"
    end
    local name = reqData.internal
    if reqData.mod and reqData.mod ~= "" then name = reqData.mod .. ":" .. name end
    detail = { name = name, damage = reqData.damage, tag = reqData.tag and unhex(reqData.tag) }
    stackType = "item"
  end
  local ok, craftable, reason = pcall(me.getCraftable, detail, stackType)
  if not ok then return nil, tostring(craftable) end
  if not craftable then return nil, reason or "no matching craftable pattern found" end
  return craftable
end

-- request([amount[, prioritizePower[, cpuName[, ignoreMissing[, lite]]]]]):
-- the last two came with OpenComputers 1.12.72 (GTNH 2.9.3) and, on the
-- 1.13 line, 1.13.3. One without them takes
-- the call but ignores them without a word, so whether they're there is
-- read from the method's documentation, which is what tostring() of a
-- method gives. Only a craftable has the method; until a request brings
-- one, the server names something craftable to look at (options_probe).
local function note_request_options(craftable)
  if requestOptions ~= nil then return end
  local ok, doc = pcall(tostring, craftable.request)
  if ok then requestOptions = doc:find("ignoreMissing", 1, true) ~= nil end
end

-- Asks AE2 for the craft with the request's options: ignore_missing
-- starts it even if ingredients are missing, lite plans it with AE2's
-- faster calculation. On an OpenComputers without them it's a plain
-- request, which AE2 may still accept. As pcall() returns.
local function request_craft(craftable, reqData)
  local ignoreMissing, lite = reqData.ignore_missing == true, reqData.lite == true
  if not requestOptions or not (ignoreMissing or lite) then
    return pcall(craftable.request, reqData.amount)
  end
  -- true and "" are the defaults: prioritize power, any CPU. lite is
  -- left out rather than false, which would turn it off on a network
  -- set to use it for everything.
  if lite then return pcall(craftable.request, reqData.amount, true, "", ignoreMissing, true) end
  return pcall(craftable.request, reqData.amount, true, "", ignoreMissing)
end

-- Why a request failed, saying so when it was asked to ignore missing
-- ingredients and couldn't.
local function failure_reason(reason, ignoreMissing)
  if ignoreMissing and not requestOptions then
    return reason .. " - ignoring missing ingredients needs GTNH 2.9.3 or newer (OpenComputers 1.12.72)"
  end
  return reason
end

-- ---------------------------------------------------------------------
-- Multiblock kits as one job. The server sends a kit as a request with
-- kit_inputs: the blocks, and the multiblock's controller named
-- "<multiblock> kit" (the request's own item and tag). A kit slot is a
-- processing pattern in an ME Interface reached through an Adapter (an
-- me_interface component) that this script may rewrite: its inputs
-- become the blocks and its output that named controller, which is
-- then requested like any other item. AE2 plans the whole kit as one
-- job, takes what's in storage, crafts the rest and pushes it all
-- through the kit interface into a subnet that leads back into the
-- network; a Fake Crafting Card in the interface ends the job there,
-- as the output never arrives. docs/in-game.md has the setup.
-- A batch (any items the player picked, to be planned together) comes
-- the same way: its output is its first item, named "<item> batch kit",
-- and its inputs may include fluids ({ type = "fluid", name, size }).
--
-- A slot is a kit slot when its pattern makes a Command Block (one the
-- player set up and that was never used) or something named "... kit"
-- or "... kit #2" (one this script rewrote): it never touches another
-- pattern. It
-- never leaves a pattern without inputs or outputs either, even between
-- two calls: AE2 marks a pattern item it can't read invalid for good.
-- A slot isn't rewritten while a request it was written for is being
-- planned or its job runs (AE2 finds where to push a step by its
-- pattern, so a job whose pattern changed would wait forever), nor
-- while any CPU is making what the slot makes.
--
-- Two kit patterns making the same name are two patterns for one
-- output, and AE2 may plan either. So the server offers a kit several
-- names (kit_names: "EBF kit", "EBF kit #2", ...) and the kit takes the
-- first one no slot in use has; a free slot that already has it is the
-- one rewritten, and any other free slot with it goes back to making a
-- Command Block.

local KIT_FRESH = "minecraft:command_block"
local KIT_SUFFIX = " kit"
-- An interface has 9 pattern slots, up to 36 with Capacity Cards.
local KIT_MAX_SLOTS = 36
-- How long a rewritten pattern may take to show up as craftable: AE2
-- re-reads the network's patterns on its next tick.
local KIT_CRAFTABLE_WAIT_SECONDS = 5

local kitHolds = {}       -- "address/slot" -> { status, since } while in use

local function is_kit_output(out)
  if type(out) ~= "table" then return false end
  if out.name == KIT_FRESH then return true end
  return out.hasTag == true and type(out.label) == "string"
    and (out.label:sub(-#KIT_SUFFIX) == KIT_SUFFIX or out.label:find(" kit #%d+$") ~= nil)
end

-- The kit slot's pattern, or nil and why it isn't one (any more).
local function kit_pattern(ks)
  local ok, pattern = pcall(ks.me.getInterfacePattern, ks.slot)
  if not ok then return nil, tostring(pattern) end
  if type(pattern) ~= "table" or not pattern.outputs or not is_kit_output(pattern.outputs[1]) then
    return nil, "not a kit pattern any more"
  end
  if pattern.isCraftable then return nil, "a crafting pattern - a kit needs a processing one" end
  return pattern
end

-- Every me_interface's kit slots. Each slot asked about takes a tick.
local function find_kit_slots()
  local found = {}
  for address in component.list("me_interface", true) do
    local me = component.proxy(address)
    if me.getInterfacePattern and me.setInterfacePatternInput then
      for slot = 1, KIT_MAX_SLOTS do
        local ok, pattern = pcall(me.getInterfacePattern, slot)
        if not ok then break end  -- past the interface's last slot
        if type(pattern) == "table" and pattern.outputs and not pattern.isCraftable
            and is_kit_output(pattern.outputs[1]) then
          found[#found + 1] = { me = me, address = address, slot = slot }
        end
      end
    end
  end
  kitSlots = found
  kitSlotsLookedAt = computer.uptime()
  return found
end

local function kit_key(ks)
  return ks.address .. "/" .. ks.slot
end

-- The highest position a pattern's stacks use (they're keyed by
-- position from 1, with gaps for empty entries).
local function last_index(list)
  local n = 0
  for k in pairs(type(list) == "table" and list or {}) do
    if type(k) == "number" and k > n then n = k end
  end
  return n
end

-- Whether a busy CPU is making what this pattern makes.
local function kit_output_busy(cpus, out)
  for _, c in ipairs(cpus) do
    if c.busy and c.cpu then
      local ok, stack = pcall(c.cpu.finalOutput)
      if ok and type(stack) == "table" and stack.name == out.name
          and (stack.damage or 0) == (out.damage or 0) and stack.label == out.label then
        return true
      end
    end
  end
  return false
end

-- The label a held slot was last written with; a slot's pattern isn't
-- read while it's held (it can't change then anyway).
local function held_label(ks)
  local hold = kitHolds[kit_key(ks)]
  return hold and hold.label
end

-- A kit slot for one of names ({ {label, tag}, ... }, the first
-- preferred): returns the slot, its pattern, the name, and the other
-- free slots with that name (to reset), or nil and why there's none.
local function choose_kit_slot(me, names)
  local cpusOk, cpus = get_cpus(me)
  if not cpusOk then cpus = {} end
  for attempt = 1, 2 do
    if attempt == 2 or not kitSlotsLookedAt then find_kit_slots() end
    local free, taken, busy = {}, {}, 0
    for _, ks in ipairs(kitSlots) do
      if kitHolds[kit_key(ks)] then
        busy = busy + 1
        if held_label(ks) then taken[held_label(ks)] = true end
      else
        local pattern = kit_pattern(ks)
        if pattern then
          local out = pattern.outputs[1]
          if kit_output_busy(cpus, out) then
            busy = busy + 1
            if out.label then taken[out.label] = true end
          else
            free[#free + 1] = { ks = ks, pattern = pattern, label = out.name ~= KIT_FRESH and out.label or nil }
          end
        end
      end
    end
    if #free > 0 then
      local name
      for _, n in ipairs(names) do
        if not taken[n.label] then name = n; break end
      end
      if not name then
        return nil, "every name for this kit is in use by another kit - try again when one finishes"
      end
      local chosen, stale = nil, {}
      for _, f in ipairs(free) do
        if f.label == name.label then
          if chosen then stale[#stale + 1] = f.ks else chosen = f end
        end
      end
      chosen = chosen or free[1]
      return chosen.ks, chosen.pattern, name, stale
    end
    if attempt == 2 and busy > 0 then
      return nil, "every kit slot is in use by another kit - try again when one finishes"
    end
  end
  return nil, "no kit slot found: put a processing pattern that makes a Command Block in the kit interface"
    .. " (see docs/in-game.md), or request each block on its own"
end

-- Rewrites the slot's pattern into the kit: the output first, then the
-- inputs over the old ones, then what's left of the old ones removed
-- from the end, so it's never empty.
local function write_kit(ks, pattern, output, inputs)
  local me = ks.me
  local function call(what, ...)
    local ok, err = pcall(me[what], ...)
    if not ok then error(what .. " failed: " .. tostring(err), 0) end
  end
  call("setInterfacePatternOutput", ks.slot, 1, output, "item")
  for i = last_index(pattern.outputs), 2, -1 do call("clearInterfacePatternOutput", ks.slot, i) end
  for i, item in ipairs(inputs) do
    -- A batch's fluids (kit_fluids in the report): AE2's fluid stack
    -- type, by fluid name and mB.
    if item.type == "fluid" then
      call("setInterfacePatternInput", ks.slot, i, { name = item.name, size = item.size }, "fluid")
    else
      call("setInterfacePatternInput", ks.slot, i, { name = item.name, damage = item.damage, size = item.size }, "item")
    end
  end
  for i = last_index(pattern.inputs), #inputs + 1, -1 do call("clearInterfacePatternInput", ks.slot, i) end
end

-- Puts a kit request into a kit slot and finds it as a craftable.
-- Returns the craftable, the slot's key (held until the job ends) and
-- the kit's name, or nil and why not.
local function prepare_kit(me, reqData)
  if type(reqData.kit_inputs) ~= "table" or #reqData.kit_inputs == 0 then
    return nil, "a kit request without blocks"
  end
  if not reqData.tag then return nil, "a kit request without its name" end
  -- A server without kit_names offers just the one.
  local names = type(reqData.kit_names) == "table" and #reqData.kit_names > 0 and reqData.kit_names
    or { { label = reqData.label, tag = reqData.tag } }
  local ks, pattern, kitName, stale = choose_kit_slot(me, names)
  if not ks then return nil, pattern end
  local key = kit_key(ks)
  kitHolds[key] = { since = computer.uptime(), label = kitName.label }
  -- The other free slots with this name make a Command Block again, so
  -- AE2 has one pattern for it. Their inputs stay: never empty.
  for _, other in ipairs(stale) do
    pcall(other.me.setInterfacePatternOutput, other.slot, 1,
      { name = KIT_FRESH, damage = 0, size = 1 }, "item")
  end
  local name = reqData.internal
  if reqData.mod and reqData.mod ~= "" then name = reqData.mod .. ":" .. name end
  local output = { name = name, damage = reqData.damage or 0, size = 1, tag = unhex(kitName.tag) }
  local ok, err = pcall(write_kit, ks, pattern, output, reqData.kit_inputs)
  if not ok then
    kitHolds[key] = nil
    return nil, "rewriting the kit pattern: " .. tostring(err)
  end
  local find = {}
  for k, v in pairs(reqData) do find[k] = v end
  find.tag = kitName.tag
  local deadline = computer.uptime() + KIT_CRAFTABLE_WAIT_SECONDS
  local craftable, findErr
  repeat
    os.sleep(0.25)
    craftable, findErr = find_craftable(me, find)
  until craftable or computer.uptime() > deadline
  if not craftable then
    kitHolds[key] = nil
    return nil, "AE2 didn't take the rewritten kit pattern: " .. tostring(findErr)
  end
  return craftable, key, kitName.label
end

local function busy_map(cpus)
  local snap = {}
  for _, c in ipairs(cpus) do
    snap[c.name] = c.busy and true or false
  end
  return snap
end

local function snapshot_cpu_busy(me)
  local ok, cpus = get_cpus(me)
  if not ok then return {} end
  return busy_map(cpus)
end

-- What a CPU's job is making, as split_mod_name() pieces - or nil when
-- the CPU has no Crafting Monitor to ask (or isn't running anything).
local function cpu_output(cpuProxy)
  local ok, stack = pcall(cpuProxy.finalOutput)
  if not ok or not stack then return nil end
  local mod, internal = split_mod_name(stack.name)
  return { mod = mod, internal = internal, damage = stack.damage, tag = stack_tag_hex(stack) }
end

-- Which CPU an accepted request went to. AE2's request() doesn't say,
-- so it's found by elimination: a CPU busy now that was idle when the
-- request was submitted and isn't already credited to another request.
-- Planning can take minutes, so other jobs (a player's, or another
-- request's) can start in that window too - a candidate whose final
-- output is known and isn't the requested item is ruled out. Fluids
-- compare the same way: finalOutput() reports a fluid job as the fluid
-- itself (name "molten.neutronium", no mod or damage - confirmed on a
-- real Molten Neutronium craft), the same form the browser sends.
-- Without a match, a lone remaining candidate is taken only if its
-- output is unknown (no Crafting Monitor to ask). nil when none can be
-- told apart - the request is still accepted, just without a pin,
-- rather than pinning its user to someone else's job.
local function find_request_cpu(cpus, entry, claimed)
  local unknown = {}
  for _, c in ipairs(cpus) do
    if c.busy and not entry.before[c.name] and not claimed[c.name] then
      local output = c.cpu and cpu_output(c.cpu)
      if output then
        if output.mod == entry.mod and output.internal == entry.internal
            and (entry.damage == nil or output.damage == entry.damage)
            and (entry.tag == nil or output.tag == nil or output.tag == entry.tag) then
          return c.name
        end
      else
        unknown[#unknown + 1] = c.name
      end
    end
  end
  if #unknown == 1 then return unknown[1] end
  return nil
end

-- Whether the job on a CPU is still the one a cancel was meant for.
-- expected is what the server last saw the CPU making; nil when that
-- wasn't reported, and then there's nothing to compare.
local function is_expected_job(cpuProxy, expected)
  if not expected or not expected.internal then return true end
  local output = cpu_output(cpuProxy)
  return output ~= nil
    and output.mod == expected.mod
    and output.internal == expected.internal
    and (expected.damage == nil or output.damage == expected.damage)
end

-- Finds a specific CPU's own callable proxy (the same `.cpu` field used
-- everywhere else in this script for activeItems()/pendingItems()/etc.)
-- by name, for cancel() - the only place this script needs to act on
-- one SPECIFIC named CPU rather than just reading getCpus()'s summary.
local function find_cpu_proxy_by_name(cpus, cpuName)
  for _, c in ipairs(cpus) do
    if c.name == cpuName then
      return c.cpu, nil
    end
  end
  return nil, "no CPU named " .. tostring(cpuName) .. " found"
end

-- One tracked in-flight request: { status (CraftingStatus handle),
-- before (CPU busy snapshot), kind, mod, internal, damage }. Lives only in this thread's own memory - if
-- craft_monitor.lua restarts mid-request, whatever was in flight is
-- lost track of. A known, accepted limitation (same category as the
-- network browser's non-persistent state) rather than something this
-- version tries to solve.
-- How long an accepted request's CraftingStatus is watched for its
-- outcome: given up once its CPU has been idle this long without
-- isDone()/isCanceled() turning true, or after the cap regardless - the
-- server judges the job without it by then anyway.
local OUTCOME_IDLE_GIVE_UP_SECONDS = 30
local OUTCOME_MAX_WATCH_SECONDS = 24 * 3600

-- Whether a CraftingStatus says its job ended: "finished", "cancelled",
-- or nil while it's running (or if it can't say). Per OC's AE2 driver,
-- both read the request's own AE2 crafting link, which the CPU marks
-- when it completes or cancels the job.
local function request_outcome(status)
  local okC, cancelled = pcall(status.isCanceled)
  if okC and cancelled == true then return "cancelled" end
  local okD, done = pcall(status.isDone)
  if okD and done == true then return "finished" end
  return nil
end

-- Whether a CraftingStatus says its job is still running: neither call
-- failed, and neither says it ended.
local function request_running(status)
  local okC, cancelled = pcall(status.isCanceled)
  local okD, done = pcall(status.isDone)
  return okC and okD and cancelled == false and done == false
end

-- Lets go of slots whose request failed or whose job ended. A job known
-- to be running keeps its slot however long it takes (one ignoring
-- missing ingredients can wait for days): rewriting its pattern would
-- leave it waiting forever. The cap is for one that can't say.
local function release_kit_holds(now)
  for key, hold in pairs(kitHolds) do
    if hold.done or (hold.status and request_outcome(hold.status))
        or (now - hold.since > OUTCOME_MAX_WATCH_SECONDS
          and not (hold.status and request_running(hold.status))) then
      kitHolds[key] = nil
    end
  end
end

local function run_craft_request_loop(me)
  local tracked = {}  -- request id -> { status = <CraftingStatus>, before = <snapshot>, ... }
  -- Accepted requests watched for how their job ends: request id ->
  -- { status, cpu, since, idleSince }.
  local watching = {}
  -- CPUs already credited to an accepted request, until they go idle -
  -- so a second request finishing planning can't claim the same one.
  local claimed = {}

  while running do
    -- Pick up any new pending requests.
    do
      local pendingResp = craft_get_json("/requests/pending")
      if pendingResp and pendingResp.options_probe and requestOptions == nil then
        local craftable = find_craftable(me, pendingResp.options_probe)
        if craftable then note_request_options(craftable) end
      end
      if pendingResp and pendingResp.requests then
        for _, reqData in ipairs(pendingResp.requests) do
          if not tracked[reqData.id] then
            local craftable, findErr, kitKey, kitLabel
            if reqData.kit_inputs then
              craftable, kitKey, kitLabel = prepare_kit(me, reqData)
              if not craftable then findErr, kitKey = kitKey, nil end
            else
              craftable, findErr = find_craftable(me, reqData)
            end
            if not craftable then
              craft_post_json("/requests/" .. reqData.id .. "/result", {
                status = "failed",
                reason = findErr,
              })
            else
              local before = snapshot_cpu_busy(me)
              note_request_options(craftable)
              local reqOk, status = request_craft(craftable, reqData)
              if not reqOk then
                if kitKey then kitHolds[kitKey] = nil end
                craft_post_json("/requests/" .. reqData.id .. "/result", {
                  status = "failed",
                  reason = failure_reason(tostring(status), reqData.ignore_missing == true),
                  label = kitLabel,
                })
              else
                tracked[reqData.id] = {
                  status = status,
                  before = before,
                  kind = reqData.kind,
                  mod = reqData.mod,
                  internal = reqData.internal,
                  damage = reqData.damage,
                  -- A kit's job is matched to its CPU without the NBT:
                  -- OC compresses the CPU's output tag its own way.
                  tag = not kitKey and reqData.tag or nil,
                  kitKey = kitKey,
                  kitLabel = kitLabel,
                  ignoreMissing = reqData.ignore_missing == true,
                }
              end
            end
          end
        end
      end
    end

    -- Pick up any new pending cancel requests. Much simpler than the
    -- craft-request flow above - cancel() (confirmed from source)
    -- resolves synchronously, no multi-poll isComputing/CraftingStatus
    -- tracking needed, just call it and report the result immediately.
    local cancelResp = craft_get_json("/cancel/pending")
    if cancelResp and cancelResp.requests and #cancelResp.requests > 0 then
      -- One getCpus() for all of them - each call blocks the computer
      -- for a server tick.
      local cpusOk, cpus = get_cpus(me)
      for _, cancelData in ipairs(cancelResp.requests) do
        local cpuProxy, findErr
        if cpusOk then
          cpuProxy, findErr = find_cpu_proxy_by_name(cpus, cancelData.cpu_name)
        else
          findErr = tostring(cpus)
        end
        if not cpuProxy then
          craft_post_json("/cancel/" .. cancelData.id .. "/result", {
            success = false,
            reason = findErr,
          })
        elseif not is_expected_job(cpuProxy, cancelData.expected_output) then
          -- The job the user saw has ended since; cancelling now would
          -- hit whatever the CPU moved on to.
          craft_post_json("/cancel/" .. cancelData.id .. "/result", {
            success = false,
            reason = "that job already ended - nothing was cancelled",
          })
        else
          local cancelOk, cancelResult = pcall(cpuProxy.cancel)
          if not cancelOk then
            craft_post_json("/cancel/" .. cancelData.id .. "/result", {
              success = false,
              reason = tostring(cancelResult),
            })
          else
            -- cancelResult is cancel()'s own boolean: true if it was
            -- actually busy and got cancelled, false if it wasn't busy
            -- (a safe AE2-side no-op, but still worth reporting back as
            -- "there was nothing to cancel" rather than a blank success).
            craft_post_json("/cancel/" .. cancelData.id .. "/result", {
              success = cancelResult and true or false,
              reason = not cancelResult and "CPU was not busy - nothing to cancel" or nil,
            })
          end
        end
      end
    end

    -- Check on everything currently in flight. Which requests finished
    -- planning is asked first, so the one getCpus() after it already
    -- shows the jobs they started.
    local planned = {}
    for reqId, entry in pairs(tracked) do
      local computingOk, computing = pcall(entry.status.isComputing)
      if computingOk and not computing then planned[reqId] = entry end
    end
    local cpusOk, cpus = get_cpus(me)
    if not cpusOk then cpus = {} end
    local busyNow = busy_map(cpus)
    for name in pairs(claimed) do
      if not busyNow[name] then claimed[name] = nil end
    end
    for reqId, entry in pairs(planned) do
      local failOk, failed, failReason = pcall(entry.status.hasFailed)
      if entry.kitKey and kitHolds[entry.kitKey] then
        -- Held until the job ends; a status that can't say when, or a
        -- request AE2 refused, lets go now.
        if (failOk and failed) or entry.status.isDone == nil or entry.status.isCanceled == nil then
          kitHolds[entry.kitKey] = nil
        else
          kitHolds[entry.kitKey].status = entry.status
        end
      end
      if failOk and failed then
        craft_post_json("/requests/" .. reqId .. "/result", {
          status = "failed",
          reason = failure_reason(tostring(failReason or "request failed"), entry.ignoreMissing),
          label = entry.kitLabel,
        })
      else
        local cpuName = cpusOk and find_request_cpu(cpus, entry, claimed) or nil
        if cpuName then claimed[cpuName] = true end
        local watch = CONFIG.WATCH_REQUEST_OUTCOMES and cpuName ~= nil
          and entry.status.isDone ~= nil and entry.status.isCanceled ~= nil
        local posted = craft_post_json("/requests/" .. reqId .. "/result", {
          status = "accepted",
          cpu_name = cpuName,
          label = entry.kitLabel,
          -- Tells the server to wait briefly for the outcome when the
          -- job ends, rather than judge it from its last samples.
          watching = watch and true or nil,
        })
        if watch and posted then
          watching[reqId] = { status = entry.status, cpu = cpuName, since = computer.uptime() }
        end
      end
      tracked[reqId] = nil
    end

    local now = computer.uptime()
    release_kit_holds(now)
    -- Kit slots are looked for again now and then (a player may add
    -- one), never while one is being used.
    if next(kitHolds) == nil and (not kitSlotsLookedAt or now - kitSlotsLookedAt > CONFIG.KIT_SCAN_SECONDS) then
      find_kit_slots()
    end
    for reqId, w in pairs(watching) do
      local outcome = request_outcome(w.status)
      if outcome and craft_post_json("/requests/" .. reqId .. "/outcome", {
            outcome = outcome,
            cpu_name = w.cpu,
          }) then
        watching[reqId] = nil
      else
        -- Also covers an outcome whose POST failed: retried next tick,
        -- until these give up on it.
        if busyNow[w.cpu] then
          w.idleSince = nil
        else
          w.idleSince = w.idleSince or now
        end
        if (w.idleSince and now - w.idleSince > OUTCOME_IDLE_GIVE_UP_SECONDS)
            or now - w.since > OUTCOME_MAX_WATCH_SECONDS then
          watching[reqId] = nil
        end
      end
    end

    os.sleep(CONFIG.CRAFT_REQUEST_POLL_SECONDS)
  end
end


-- Compact "GUI": redraws a fixed handful of lines in place each cycle
-- instead of scrolling a log. This is what replaces the old per-CPU
-- print loop, which was the actual source of the slowness - a real
-- terminal redraw/scroll for every one of 30+ lines, every cycle, adds
-- up fast even though the AE2 calls themselves are cheap.
-- How long this computer has been up, as h:mm:ss: real time, where
-- os.date() reads the in-game clock, which runs 72x faster (http.lua).
local function uptime_text()
  local s = math.floor(computer.uptime())
  return string.format("%d:%02d:%02d", s // 3600, s // 60 % 60, s % 60)
end

local function draw_status(kind, cpus, busy, post_ok, post_err, errors)
  term.clear()
  term.setCursor(1, 1)
  print("=== GTNH Craft Monitor ===")
  print("Component:    " .. kind)
  print("Last poll:    " .. uptime_text() .. " after boot")

  print(string.format("CPUs:         %d total (%d busy, %d idle)", cpus, busy, cpus - busy))
  print("Last POST:    " .. (post_ok and "OK" or ("FAILED - " .. tostring(post_err))))

  if #errors > 0 then
    print(string.format("Read errors:  %d this cycle (set CONFIG.VERBOSE = true for detail)", #errors))
  else
    print("Read errors:  none")
  end

  print("")
  print("Polling every " .. CONFIG.POLL_SECONDS .. "s. 'rc craft_monitor stop' to stop.")
end

-- Only problems are printed: this runs after boot has drawn the shell
-- prompt, so a line printed here lands where the shell thinks its cursor
-- is, and the next command gets typed over it.
local function service_loop()
  local me, kind = find_me_component()
  if not me then
    print("[craft_monitor] No me_controller / me_interface found. Check Adapter placement.")
    running = false
    return
  end

  if not component.isAvailable("internet") then
    print("[craft_monitor] No Internet Card installed.")
    running = false
    return
  end

  if not me.getCpus then
    print("[craft_monitor] This component has no getCpus() method - unexpected AE2/OC bridge version.")
    running = false
    return
  end

  if CONFIG.DEBUG_DUMP then
    -- get_cpus(), so DEBUG_CPU_FILTER takes the names the page shows.
    local cpusOk, raw = get_cpus(me)
    if not cpusOk then error(raw, 0) end
    print("[craft_monitor] getCpus() returned " .. tostring(#raw) .. " CPU(s).")
    print("[craft_monitor] Sending dumps to the server - check " .. CONFIG.URL:gsub("/api/crafts$", "/api/debug") .. " in a browser once this finishes.")
    for i, row in ipairs(raw) do
      -- Optional: set CONFIG.DEBUG_CPU_FILTER = "W01" (a CPU name) to
      -- only dump that one CPU, instead of posting all of them - keeps
      -- the debug page small and easy to read when you just need to
      -- inspect one specific item/fluid.
      if not CONFIG.DEBUG_CPU_FILTER or row.name == CONFIG.DEBUG_CPU_FILTER then
        local summary = string.format("CPU %d: name=%s busy=%s storage=%s coprocessors=%s",
          i, tostring(row.name), tostring(row.busy), tostring(row.storage), tostring(row.coprocessors))
        if row.cpu then
          -- Full row dump (everything getCpus() gave us for this CPU,
          -- minus the callable cpu proxy itself which serialization
          -- can't handle) - catches any field we don't already know to
          -- look for, like a possible suspended/paused flag we've never
          -- printed because we only ever pulled out 4 specific keys.
          local rowCopy = {}
          for k, v in pairs(row) do
            if k ~= "cpu" then rowCopy[k] = v end
          end
          local rowOk, rowSerialized = pcall(serialization.serialize, rowCopy, true)
          local rowDump = "full row (minus cpu proxy):\n" ..
            (rowOk and rowSerialized or ("serialize failed: " .. tostring(rowSerialized)))

          -- Speculative probes: plausible method names for a
          -- suspend/pause signal we have no confirmed documentation
          -- for. Harmless if any don't exist - pcall just reports that
          -- cleanly instead of erroring the whole dump.
          local probeNames = {"isSuspended", "isPaused", "suspended", "paused", "getSuspended", "getPaused"}
          local probeLines = {}
          for _, pname in ipairs(probeNames) do
            if row.cpu[pname] then
              local pok, pval = pcall(row.cpu[pname])
              probeLines[#probeLines + 1] = pname .. "() = " .. (pok and tostring(pval) or ("ERROR: " .. tostring(pval)))
            else
              probeLines[#probeLines + 1] = pname .. " -> method does not exist"
            end
          end
          local probeDump = "speculative method probes:\n" .. table.concat(probeLines, "\n")

          local ok, active = pcall(row.cpu.activeItems)
          local ok2, pending = pcall(row.cpu.pendingItems)
          local ok3, stored = pcall(row.cpu.storedItems)
          local text = summary
            .. "\n\n" .. rowDump
            .. "\n\n" .. probeDump
            .. "\n\nactiveItems ok=" .. tostring(ok) .. "\n" .. serialization.serialize(active, true)
            .. "\n\npendingItems ok=" .. tostring(ok2) .. "\n" .. serialization.serialize(pending, true)
            .. "\n\nstoredItems ok=" .. tostring(ok3) .. "\n" .. serialization.serialize(stored, true)
          post_debug("cpu-" .. tostring(row.name), text)
        else
          post_debug("cpu-" .. tostring(row.name), summary .. "\n(no cpu proxy field)")
        end
      end
    end
    print("[craft_monitor] Done. Set DEBUG_DUMP = false to start normal polling.")
    running = false
    return
  end

  if me.getCraftable then
    thread.create(function()
      run_craft_request_loop(me)
    end):detach()
  else
    print("[craft_monitor] No getCraftable() method on this component (OpenComputers older than 1.12.47?) - craft requests won't be available.")
  end

  while running do
    local ok, raw = get_cpus(me)
    local errors, cpus, busy = {}, 0, 0
    local post_ok, post_err = false, "getCpus() failed"

    if ok then
      local jobs, encodeErr
      cpus = #raw
      jobs, errors, encodeErr, busy = extract_jobs(raw)
      raw = nil
      -- No timestamp field sent here - OC's os.time() is in-game clock
      -- time, not a Unix timestamp (see oc/power_monitor.lua's comment
      -- on this for the full explanation). The server already stamps
      -- arrival time with its own real clock, which is what /api/crafts's
      -- age_seconds is actually built from - the game_timestamp field
      -- this used to send was stored server-side but never used for
      -- anything, so removed rather than left as a misleading value.
      if jobs then
        post_ok, post_err = post_report(kind, jobs)
      else
        post_err = encodeErr
      end
      -- Kept until a report carrying them gets through.
      if post_ok then ended = {} end
    else
      post_err = tostring(raw)
    end
    -- Nothing from this report is held through the wait below.
    raw = nil

    if not CONFIG.SHOW_STATUS then
      -- Stay fully quiet - this terminal belongs to another script
      -- (network_browser.lua or power_monitor.lua) to draw on instead.
    elseif CONFIG.VERBOSE then
      -- verbose mode: leave the per-CPU lines from extract_jobs() as a
      -- scrolling log, skip the redraw entirely.
      print("[craft_monitor] Last POST: " .. (post_ok and "OK" or ("FAILED - " .. tostring(post_err))))
    else
      draw_status(kind, cpus, busy, post_ok, post_err, errors)
    end

    if not running then break end
    -- Plain os.sleep, not event.pull(..., "interrupted") - that
    -- listened for OC's global Ctrl+Alt+C signal, which is genuinely
    -- ambiguous now that three independent rc services can all be
    -- running as separate background threads at once: whether that
    -- signal reaches one, several, or all of their event.pull() calls
    -- isn't something this could verify, and it would undermine the
    -- whole point of converting to rc (independent per-service stop)
    -- if it could. `rc craft_monitor stop` - which just flips `running`
    -- - is the one sanctioned way to stop this service now.
    -- With WATCH_SECONDS set, the wait is split into ticks that look at
    -- the busy CPUs (watch_cpus()), and a job ending cuts it short.
    local nextPoll = computer.uptime() + CONFIG.POLL_SECONDS
    local watch = CONFIG.WATCH_SECONDS or 0
    while running and computer.uptime() < nextPoll do
      if watch > 0 then
        os.sleep(math.min(watch, nextPoll - computer.uptime()))
        if running and watch_cpus(me) then break end
      else
        os.sleep(nextPoll - computer.uptime())
      end
    end
  end
end

-- rc calls these as plain global functions (no local scope - loaded in
-- a sandboxed environment per OC's own rc documentation), not a
-- returned table. The rc system doesn't wait for start() to finish, so
-- it hands off to its own thread and returns quickly rather than
-- looping directly - a bare while-true here would hang `rc craft_monitor
-- start` itself forever. This starts BOTH loops (main status + the
-- separate craft-request loop, spawned from inside service_loop as
-- before) under the SAME running flag.
local worker = nil

-- What service_loop died of, if it did: { message, uptime }, kept
-- until it dies again (start() leaves it), so it outlives gcm_agent's
-- restart. A global, so it's in rc.loaded[name] like stopped_on_purpose,
-- where gcm_agent reads it for the page. Re-raised afterwards, so OpenOS
-- still logs it to /tmp/event.log. Only tostring() in the handler:
-- running out of memory is the likely error, and network_browser's
-- traceback (crash_report()) is more than this needs.
local function run_service_loop()
  local ok, err = xpcall(service_loop, tostring)
  if not ok then
    last_error = { message = tostring(err):sub(1, 300), uptime = computer.uptime() }
    error(err, 0)
  end
end

-- Whether the loop's thread is alive: false after stop(), and also after
-- it died of an error (running stays true then). gcm_agent reports it.
function is_running()
  return worker ~= nil and worker:status() ~= "dead"
end

function start()
  if is_running() then
    print("[craft_monitor] Already running.")
    return
  end
  running = true
  stopped_on_purpose = false
  worker = thread.create(run_service_loop)
  worker:detach()
end

-- Optional per OC's rc docs, but defined so `rc craft_monitor restart`
-- gets its default stop-then-start behavior. Just flips a flag both
-- loops check - not a thread kill. Any craft request already in flight
-- when stop() is called is unaffected either way (same limitation as
-- before this conversion - craft_monitor restarting mid-request loses
-- track of it, a known, accepted limitation).
-- stopped_on_purpose (a global, so in rc.loaded[name]) tells gcm_agent
-- not to restart it.
function stop()
  print("[craft_monitor] " .. (is_running() and "Stopping." or "Not running."))
  running = false
  stopped_on_purpose = true
end

function status()
  print("[craft_monitor] " .. (is_running() and "running" or "stopped"))
end
