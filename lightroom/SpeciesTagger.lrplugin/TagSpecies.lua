-- Tag Species with AI: runs species_tagger.py on each selected CR2, CR3 or DNG and writes the result into
-- the catalogue as a keyword (Species > <common name>) plus the plugin's metadata fields.

local LrApplication = import 'LrApplication'
local LrBinding = import 'LrBinding'
local LrDate = import 'LrDate'
local LrDialogs = import 'LrDialogs'
local LrFileUtils = import 'LrFileUtils'
local LrFunctionContext = import 'LrFunctionContext'
local LrLogger = import 'LrLogger'
local LrPathUtils = import 'LrPathUtils'
local LrProgressScope = import 'LrProgressScope'
local LrTasks = import 'LrTasks'
local LrView = import 'LrView'

local Json = require 'Json'
local Settings = require 'Settings'
local SubjectDistance = require 'SubjectDistance'

local logger = LrLogger('SpeciesTagger')
logger:enable('logfile')   -- %LOCALAPPDATA%\Adobe\Lightroom\Logs\LrClassicLogs\SpeciesTagger.log

local PARENT_KEYWORD = 'Species'
local CHECK_KEYWORD = '_check'
-- File types species_tagger.py reads (its READERS).
local SUPPORTED = { cr2 = true, cr3 = true, dng = true }
local WRITE_EVERY = 10     -- save to the catalogue after this many photos, so a crash loses little
local KEEP_RUNS = 5        -- run folders kept in %TEMP%\AISpeciesTagger for looking back at logs
-- A run refreshes prefs.runAliveAt while it works; one not refreshed for this long has ended
-- without clearing its marker (Lightroom quit, the plugin was reloaded, the task died).
local RUN_ALIVE_SECONDS = 180

---------------------------------------------------------------- helpers

local function trim(s)
	return (string.gsub(s or '', '^%s*(.-)%s*$', '%1'))
end

-- One argument for cmd.exe and Python's argv parsing. cmd expands %VAR% even inside quotes and
-- a quote inside an argument would end it, so both are removed; a trailing backslash would
-- escape the closing quote, so it goes too.
local function quoteArg(s)
	s = string.gsub(s or '', '["%%\r\n]', '')
	s = string.gsub(s, '\\+$', '')
	return '"' .. s .. '"'
end

local function fileName(path)
	return LrPathUtils.leafName(path)
end

-- Location for the model: the photo's own IPTC location fields, else its GPS position.
local function photoLocation(photo)
	local parts = {}
	for _, key in ipairs { 'location', 'city', 'stateProvince', 'country' } do
		local v = trim(photo:getFormattedMetadata(key))
		-- State may hold a subject distance for sorting (SubjectDistance.lua), not a place.
		if v ~= '' and not (key == 'stateProvince' and SubjectDistance.isDistanceState(v)) then
			parts[#parts + 1] = v
		end
	end
	if #parts > 0 then
		return table.concat(parts, ', ')
	end
	local gps = photo:getRawMetadata('gps')
	if gps and gps.latitude and gps.longitude then
		return string.format('GPS %.5f, %.5f', gps.latitude, gps.longitude)
	end
	return nil
end

-- How many photos the script works on at once, from prefs (1 to 8).
local function workerCount(prefs)
	local n = math.floor(tonumber(prefs.workers) or 4)
	return math.max(1, math.min(8, n))
end

-- One script run for the whole job file; photos, their locations and bursts are in the file.
local function buildCommand(prefs, jobsPath, outDir, logPath)
	local parts = {
		-- -u: unbuffered, so the log (and the live console) shows each line as it happens
		quoteArg(prefs.pythonPath), '-u', quoteArg(prefs.scriptPath),
		'--jobs', quoteArg(jobsPath),
		'--no-sidecar',
		'--out', quoteArg(outDir),
		'--backend', Settings.BACKENDS[prefs.backend] and prefs.backend or 'claude-cli',
		'--workers', tostring(workerCount(prefs)),
	}
	if trim(prefs.model) ~= '' then
		parts[#parts + 1] = '--model'
		parts[#parts + 1] = quoteArg(trim(prefs.model))
	end
	-- The AI that will actually be called: the backend, or BioCLIP's fallback.
	local ai = prefs.backend
	if prefs.backend == 'bioclip' then
		ai = nil
		if trim(prefs.speciesList or '') ~= '' then
			parts[#parts + 1] = '--species-list'
			parts[#parts + 1] = quoteArg(trim(prefs.speciesList))
		end
		if Settings.BACKENDS[prefs.fallback or ''] and prefs.fallback ~= 'bioclip' then
			ai = prefs.fallback
			parts[#parts + 1] = '--fallback'
			parts[#parts + 1] = prefs.fallback
			parts[#parts + 1] = '--fallback-below'
			parts[#parts + 1] = string.format('%.2f', tonumber(prefs.fallbackBelow) or 0.9)
		end
	end
	if ai == 'claude-cli' and trim(prefs.claudePath) ~= '' then
		parts[#parts + 1] = '--claude-path'
		parts[#parts + 1] = quoteArg(trim(prefs.claudePath))
	end
	local cmd = table.concat(parts, ' ') .. ' >> ' .. quoteArg(logPath) .. ' 2>&1'
	if WIN_ENV then
		-- cmd /c strips the first and last quote of a line that starts with one; wrap the whole
		-- line so the quotes around the paths survive.
		cmd = '"' .. cmd .. '"'
	end
	return cmd
end

-- The console closes when it reads this line, which endConsole appends when the run ends.
local CONSOLE_END = '### AI Species Tagger: run finished ###'

-- console.ps1: follow the log, colour failures and the model's thoughts, and close 10 seconds
-- after the end marker. A script file avoids quoting a long command through cmd /c. With several
-- photos at once, each indented line has the photo's [tag] after the indent.
-- The script's "#status" lines aren't shown; they feed a status bar pinned to the top row (a VT
-- scroll region keeps the log scrolling below it), with a clock that ticks between lines. The
-- log is read in a loop rather than with Get-Content -Wait, which only acts on new lines.
-- No '%' in here except the two %s: the text goes through string.format.
local CONSOLE_SCRIPT = [=[
$Host.UI.RawUI.WindowTitle = 'AI Species Tagger'
$logPath = '%s'
$endMarker = '%s'
$E = [char]27

# Windows PowerShell doesn't always turn on VT escape codes for its window.
try {
    Add-Type -Namespace AST -Name Con -MemberDefinition @'
[DllImport("kernel32.dll")] public static extern System.IntPtr GetStdHandle(int h);
[DllImport("kernel32.dll")] public static extern bool GetConsoleMode(System.IntPtr h, out int m);
[DllImport("kernel32.dll")] public static extern bool SetConsoleMode(System.IntPtr h, int m);
'@
    $h = [AST.Con]::GetStdHandle(-11)
    $m = 0
    if ([AST.Con]::GetConsoleMode($h, [ref]$m)) { [void][AST.Con]::SetConsoleMode($h, $m -bor 4) }
} catch {}

$clock = [Diagnostics.Stopwatch]::StartNew()
$stat = $null       # the last #status line, as a hashtable
$statAt = 0.0       # $clock seconds when it arrived
$height = 0         # window height the scroll region was set for
$finalEl = $null    # elapsed time, frozen once the run ends

function Format-Time($s) {
    $s = [int][math]::Floor([math]::Max(0, $s))
    $hh = [math]::Floor($s / 3600)
    $mm = [math]::Floor(($s - $hh * 3600) / 60)
    $ss = $s - $hh * 3600 - $mm * 60
    if ($hh -gt 0) { '{0}:{1:00}:{2:00}' -f $hh, $mm, $ss } else { '{0}:{1:00}' -f $mm, $ss }
}

function Show-Status {
    $w = [Console]::WindowWidth
    $hgt = [Console]::WindowHeight
    if ($hgt -ne $script:height) {
        # Log lines scroll in rows 2 to the bottom; row 1 is the status bar.
        if ($script:height -eq 0) { [Console]::Write("$E[2J$E[2;$($hgt)r$E[2;1H") }
        else { [Console]::Write("$E[2;$($hgt)r$E[$($hgt);1H") }
        $script:height = $hgt
    }
    $now = $clock.Elapsed.TotalSeconds
    $el = if ($script:finalEl -ne $null) { $script:finalEl }
          elseif ($script:stat) { $script:stat.t + $now - $script:statAt } else { $now }
    if ($script:stat) {
        $st = $script:stat
        $text = " $($st.done) of $($st.total) done   ok $($st.ok)   no wildlife $($st.none)   " +
                "reused $($st.reused)   failed $($st.failed)   elapsed $(Format-Time $el)"
        if ($st.done -gt 0 -and $st.done -lt $st.total -and $script:finalEl -eq $null) {
            $left = $st.t / $st.done * ($st.total - $st.done) - ($el - $st.t)
            $text += "   about $(Format-Time $left) left"
        }
    } else {
        $text = " Starting...   elapsed $(Format-Time $el)"
    }
    if ($script:finalEl -ne $null) { $text += "   finished" }
    $text = $text.PadRight($w - 1).Substring(0, [math]::Max(0, $w - 1))
    [Console]::Write("${E}7$E[1;1H$E[7m$text$E[0m${E}8")
}

$fs = New-Object IO.FileStream($logPath, [IO.FileMode]::Open, [IO.FileAccess]::Read,
    [IO.FileShare]'ReadWrite, Delete')
$reader = New-Object IO.StreamReader($fs, [Text.Encoding]::UTF8)
$buf = ''
$drawn = -1
while ($true) {
    $chunk = $reader.ReadToEnd()
    if ($chunk) {
        $buf += $chunk
        $lines = $buf -split "`n"
        $buf = $lines[$lines.Count - 1]   # a line still being written
        for ($i = 0; $i -lt $lines.Count - 1; $i++) {
            $line = $lines[$i].TrimEnd("`r")
            if ($line -eq $endMarker) {
                $finalEl = if ($stat) { $stat.t + $clock.Elapsed.TotalSeconds - $statAt } else { $clock.Elapsed.TotalSeconds }
                Show-Status
                Write-Host ''
                Write-Host 'Run finished. This window closes in 10 seconds.' -ForegroundColor Green
                Start-Sleep -Seconds 10
                exit
            }
            if ($line -match '^#status (.*)') {
                $new = @{}
                foreach ($kv in ($matches[1] -split ' ')) {
                    $k, $v = $kv -split '=', 2
                    $new[$k] = [double]$v
                }
                $stat = $new
                $statAt = $clock.Elapsed.TotalSeconds
                Show-Status
                continue
            }
            if ($line -match 'FAILED|Traceback|Error') { Write-Host $line -ForegroundColor Red }
            elseif ($line -match '^   (\[[^\]]*\] )?\| ') { Write-Host $line -ForegroundColor DarkCyan }
            elseif ($line -match '^== ') { Write-Host $line -ForegroundColor Yellow }
            else { Write-Host $line }
        }
    } else {
        Start-Sleep -Milliseconds 200
    }
    $sec = [int][math]::Floor($clock.Elapsed.TotalSeconds)
    if ($sec -ne $drawn -or [Console]::WindowHeight -ne $height) {
        $drawn = $sec
        Show-Status
    }
}
]=]

-- Opens a PowerShell window that follows this run's log as it's written.
local function openConsole(workDir, logPath)
	local f = io.open(logPath, 'ab')   -- the console opens it for reading, so it must exist
	if f then
		f:close()
	end
	local scriptPath = LrPathUtils.child(workDir, 'console.ps1')
	local quoted = string.gsub(logPath, "'", "''")
	local s = io.open(scriptPath, 'wb')
	if not s then
		logger:warn("Couldn't write " .. scriptPath)
		return
	end
	-- UTF-8 with a BOM, so Windows PowerShell 5.1 reads a non-ASCII path correctly.
	s:write('\239\187\191' .. string.format(CONSOLE_SCRIPT, quoted, CONSOLE_END))
	s:close()
	local cmd = 'start "AI Species Tagger" powershell.exe -NoProfile -ExecutionPolicy Bypass -File '
		.. quoteArg(scriptPath)
	logger:info('Console: ' .. cmd)
	-- Wrapped in quotes for the same cmd /c reason as in buildCommand.
	LrTasks.execute('"' .. cmd .. '"')
end

-- Sorts `work` by capture time and, when `enabled`, numbers its bursts in c.burst: consecutive
-- frames from the same camera body at most burstGap seconds apart, and within burstMaxSpan
-- seconds of the burst's first frame (so a long sequence is re-checked now and then, e.g. in
-- case a different bird turns up). Photos with no capture time get no burst.
local function markBursts(work, prefs, enabled)
	for _, c in ipairs(work) do
		local t = c.photo:getRawMetadata('dateTimeOriginal')
		c.time = type(t) == 'number' and t or nil
		c.camera = (c.photo:getFormattedMetadata('cameraSerialNumber') or '') .. '|'
			.. (c.photo:getFormattedMetadata('cameraModel') or '')
	end
	table.sort(work, function(a, b)
		if a.time and b.time then
			if a.time ~= b.time then
				return a.time < b.time
			end
		elseif a.time or b.time then
			return a.time ~= nil   -- photos with a time first
		end
		return a.path < b.path
	end)
	if not enabled then
		return
	end
	local gap = tonumber(prefs.burstGap) or 2
	local span = tonumber(prefs.burstMaxSpan) or 10
	local id, first, prev = 0, nil, nil
	for _, c in ipairs(work) do
		if c.time then
			local same = prev and prev.time and c.camera == prev.camera
				and c.time - prev.time <= gap and c.time - first.time <= span
			if not same then
				id = id + 1
				first = c
			end
			c.burst = id
		end
		prev = c
	end
end

-- Tells the console the run is over, so it closes.
local function endConsole(logPath)
	local f = io.open(logPath, 'ab')
	if f then
		f:write('\r\n' .. CONSOLE_END .. '\r\n')
		f:close()
	end
end

-- Deletes a file, or a folder and everything in it, file by file. Anything in use (e.g. a log
-- open in a console) is left for a later run to remove.
local function deleteTree(path)
	if LrFileUtils.exists(path) == 'directory' then
		local entries = {}
		for entry in LrFileUtils.directoryEntries(path) do
			entries[#entries + 1] = entry
		end
		for _, entry in ipairs(entries) do
			deleteTree(entry)
		end
	end
	if LrFileUtils.exists(path) then
		LrTasks.pcall(LrFileUtils.delete, path)
	end
end

-- Removes run folders beyond the latest KEEP_RUNS (`current` among them), in a background task:
-- a big run leaves thousands of files, and deleting them used to hold up the next run's start
-- (and its console) for minutes. On Windows one rmdir per folder is far quicker than deleting
-- file by file from Lua. Anything in use (a log open in a console) is left for a later run.
local function pruneOldRuns(base, current)
	LrTasks.startAsyncTask(function()
		-- Left at the top level by versions before run folders.
		for _, name in ipairs { 'output', 'python.log', 'result.json' } do
			deleteTree(LrPathUtils.child(base, name))
		end
		local old = {}
		for entry in LrFileUtils.directoryEntries(base) do
			if entry ~= current and string.find(LrPathUtils.leafName(entry), '^run%-') then
				old[#old + 1] = entry
			end
		end
		table.sort(old)
		for i = 1, #old - (KEEP_RUNS - 1) do   -- the current run is the other one kept
			if WIN_ENV then
				-- Wrapped in quotes for the cmd /c reason given in buildCommand.
				LrTasks.pcall(LrTasks.execute, '"rmdir /s /q ' .. quoteArg(old[i]) .. '"')
			else
				deleteTree(old[i])
			end
		end
	end, 'AISpeciesTagger cleanup')
end

-- A fresh folder for this run under %TEMP%\AISpeciesTagger (run-YYYYMMDD-HHMMSS), so runs never
-- share a log or result file, and a console left open on an old log can't block a new run.
-- Older run folders are then pruned in the background.
local function newWorkDir()
	local base = LrPathUtils.child(LrPathUtils.getStandardFilePath('temp'), 'AISpeciesTagger')
	LrFileUtils.createAllDirectories(base)
	local stamp = LrDate.timeToUserFormat(LrDate.currentTime(), '%Y%m%d-%H%M%S')
	local dir = LrFileUtils.chooseUniqueFileName(LrPathUtils.child(base, 'run-' .. stamp))
	LrFileUtils.createAllDirectories(dir)
	pruneOldRuns(base, dir)
	return dir
end

-- Starts the script in its own task, so this one can collect results and update the progress
-- bar meanwhile. The returned table's `finished` turns true, with `exitCode` set, when it exits.
local function startScript(cmd)
	local run = { finished = false }
	logger:info('Running: ' .. cmd)
	LrTasks.startAsyncTask(function()
		-- LrTasks.pcall, not pcall: execute yields while the script runs, and plain pcall
		-- can't be yielded across ("Yielding is not allowed within a C or metamethod call").
		local ok, code = LrTasks.pcall(LrTasks.execute, cmd)
		run.exitCode = ok and code or ('failed to start: ' .. tostring(code))
		logger:info('Exit code: ' .. tostring(run.exitCode))
		run.finished = true
	end, 'AISpeciesTagger script')
	return run
end

-- Decodes one photo's result file. Returns the record, or nil and an error message.
local function readResult(resultPath)
	local ok, record = pcall(Json.decode, LrFileUtils.readFile(resultPath))
	if not ok then
		return nil, "Couldn't read the result: " .. tostring(record)
	end
	if not record.ok then
		return nil, record.error or "the script reported a failure"
	end
	if type(record.result) ~= 'table' then
		return nil, "the script returned no identification"
	end
	return record
end

---------------------------------------------------------------- keywords

-- Keyword names are case-insensitive in Lightroom, so match that way.
local function findKeyword(catalog, name, parent)
	local list = parent and parent:getChildren() or catalog:getKeywords()
	local wanted = string.lower(name)
	for _, kw in ipairs(list) do
		if string.lower(kw:getName()) == wanted then
			return kw
		end
	end
	return nil
end

-- Finds or creates a keyword. Runs its own write transaction, so call it outside one.
-- The keyword is looked up again after the transaction rather than trusting the object
-- returned inside it.
local function ensureKeyword(catalog, name, parent, synonyms, includeOnExport)
	local kw = findKeyword(catalog, name, parent)
	if kw then
		return kw
	end
	catalog:withWriteAccessDo("AI Species Tagger: add keyword", function()
		catalog:createKeyword(name, synonyms or {}, includeOnExport, parent, true)
	end, { timeout = 60 })
	kw = findKeyword(catalog, name, parent)
	if not kw then
		error("Couldn't create the keyword " .. name)
	end
	return kw
end

local function isAiKeyword(kw, name)
	local parent = kw:getParent()
	return parent ~= nil
		and string.lower(parent:getName()) == string.lower(PARENT_KEYWORD)
		and parent:getParent() == nil
		and string.lower(kw:getName()) == string.lower(name)
end

-- Keyword name for a result: common name, else scientific name. Commas would split it when
-- typed back into Lightroom, so they become spaces.
local function speciesKeywordName(r)
	local name = trim(r.common_name)
	if name == '' then
		name = trim(r.scientific_name)
	end
	name = trim(string.gsub(name, ',', ' '))
	return name ~= '' and name or nil
end

---------------------------------------------------------------- writing to the catalogue

local function confidenceBand(r, prefs)
	if not r.is_wildlife then
		return 'none'
	end
	local c = tonumber(r.confidence) or 0
	if c >= (tonumber(prefs.highThreshold) or 0.9) then
		return 'high'
	elseif c < (tonumber(prefs.checkThreshold) or 0.7) then
		return 'low'
	end
	return 'medium'
end

-- True only for an existing file directly inside `dir` (the run's output folder). The script
-- reports which files it wrote for each photo; this keeps a wrong path in a result file from
-- ever deleting anything outside that folder. A path that doesn't match is left alone, and goes
-- when the run folder is pruned.
local function isFileIn(path, dir)
	if type(path) ~= 'string' then
		return false
	end
	local function norm(p)
		return string.lower((string.gsub(p, '/', '\\')))
	end
	local leaf = LrPathUtils.leafName(path)
	return norm(LrPathUtils.parent(path) or '') == norm(dir)
		and leaf ~= '' and leaf ~= '.' and leaf ~= '..'
		and LrFileUtils.exists(path) == 'file'
end

local function alternativesText(r)
	local out = {}
	for _, a in ipairs(r.alternatives or {}) do
		out[#out + 1] = string.format('%s (%s)', a.common_name or '?', a.scientific_name or '?')
	end
	return #out > 0 and table.concat(out, '; ') or nil
end

local function nonEmpty(s)
	if s == nil then
		return nil
	end
	s = trim(tostring(s))
	return s ~= '' and s or nil
end

-- Lightroom refuses a searchable field's value longer than 511 bytes ("searchable string
-- length" error), which long AI notes can reach. Cuts it to fit, on a UTF-8 character boundary,
-- ending with an ellipsis.
local MAX_SEARCHABLE = 511
local function fitSearchable(s)
	if s == nil or #s <= MAX_SEARCHABLE then
		return s
	end
	local cut = MAX_SEARCHABLE - 3   -- room for the 3-byte ellipsis
	while cut > 0 and string.byte(s, cut + 1) and string.byte(s, cut + 1) >= 0x80
			and string.byte(s, cut + 1) < 0xC0 do
		cut = cut - 1   -- don't split a multi-byte character
	end
	return trim(string.sub(s, 1, cut)) .. '\226\128\166'
end

-- Prepare everything that needs reads or its own transactions, then apply all items in one
-- write transaction (one Undo step per batch).
local function flush(catalog, pending, keywords, prefs, stats, outDir)
	if #pending == 0 then
		return
	end

	-- One focus_distance.py run for the batch (no AI call; only the files' metadata is read).
	local photos = {}
	for i, item in ipairs(pending) do
		photos[i] = item.photo
	end
	for i, d in ipairs(SubjectDistance.readMany(photos)) do
		pending[i].distance = d
	end

	for _, item in ipairs(pending) do
		local r = item.record.result
		item.band = confidenceBand(r, prefs)
		item.keywordName = r.is_wildlife and speciesKeywordName(r) or nil
		if item.keywordName then
			local synonyms = {}
			local sci = trim(r.scientific_name)
			if sci ~= '' and string.lower(sci) ~= string.lower(item.keywordName) then
				synonyms[1] = sci
			end
			item.keyword = ensureKeyword(catalog, item.keywordName, keywords.parent, synonyms, true)
		end

		-- Keywords this plugin added on an earlier run, to replace.
		item.remove = {}
		local oldName = item.photo:getPropertyForPlugin(_PLUGIN, 'commonName')
		for _, kw in ipairs(item.photo:getRawMetadata('keywords') or {}) do
			if (oldName and isAiKeyword(kw, oldName) and oldName ~= item.keywordName)
				or (isAiKeyword(kw, CHECK_KEYWORD) and item.band ~= 'low') then
				item.remove[#item.remove + 1] = kw
			end
		end
	end

	local status = catalog:withWriteAccessDo("Tag species with AI", function()
		for _, item in ipairs(pending) do
			local photo, rec, r = item.photo, item.record, item.record.result
			for _, kw in ipairs(item.remove) do
				photo:removeKeyword(kw)
			end
			if item.keyword then
				photo:addKeyword(item.keyword)
			end
			if item.band == 'low' then
				photo:addKeyword(keywords.check)
			end

			local function set(id, value)
				local v = nonEmpty(value)
				if type(v) == 'string' then
					v = fitSearchable(v)
				end
				photo:setPropertyForPlugin(_PLUGIN, id, v)
			end
			set('commonName', item.keywordName)
			set('scientificName', r.is_wildlife and r.scientific_name or nil)
			set('group', r.is_wildlife and r.group or nil)   -- nil clears one from an earlier run
			set('rank', r.is_wildlife and r.rank or nil)
			set('confidence', r.is_wildlife and string.format('%.2f', tonumber(r.confidence) or 0) or nil)
			set('confidenceBand', item.band)
			set('notes', r.notes)
			set('alternatives', alternativesText(r))
			set('location', rec.location)
			set('focusSource', rec.focus_source)
			set('identifiedFrom', rec.identified_from)   -- nil clears an earlier reused ID
			set('model', rec.model)
			set('taggedAt', rec.tagged_at)
			SubjectDistance.set(photo, item.distance)
		end
	end, { timeout = 120 })

	if status ~= 'executed' then
		-- Results are still listed in the log; nothing was written for this batch.
		for _, item in ipairs(pending) do
			stats.failed[#stats.failed + 1] = fileName(item.path) .. ": catalogue was busy, not saved"
		end
		logger:error('Write transaction status: ' .. tostring(status))
	else
		for _, item in ipairs(pending) do
			stats[item.band] = stats[item.band] + 1
			-- The result is in the catalogue now; its crop and previews are only worth keeping
			-- for a Low-confidence ID someone may want to check.
			if item.band ~= 'low' then
				for _, file in ipairs(item.files or {}) do
					if isFileIn(file, outDir) then
						LrTasks.pcall(LrFileUtils.delete, file)
					else
						logger:warn('Not deleting ' .. tostring(file) .. ': not a file in ' .. outDir)
					end
				end
			end
		end
	end
	for i = #pending, 1, -1 do
		pending[i] = nil
	end
end

---------------------------------------------------------------- dialog

-- `tagged`: how many of the `count` photos this plugin has tagged before.
local function askOptions(context, prefs, count, tagged, skippedText)
	local f = LrView.osFactory()
	local bind = LrView.bind
	local props = LrBinding.makePropertyTable(context)
	props.location = prefs.lastLocation or ''
	props.usePhotoLocation = prefs.usePhotoLocation ~= false
	props.skipTagged = prefs.skipTagged ~= false
	props.reuseBursts = prefs.reuseBursts ~= false
	props.backend = prefs.backend
	props.fallback = Settings.BACKENDS[prefs.fallback or ''] and prefs.fallback or ''
	props.fallbackBelow = tonumber(prefs.fallbackBelow) or 0.9
	props.showConsole = prefs.showConsole == true
	local isBioclip = bind { key = 'backend', transform = function(v) return v == 'bioclip' end }

	local contents = f:column {
		bind_to_object = props,
		spacing = f:control_spacing(),
		f:static_text { title = string.format("%d CR2/CR3/DNG photo(s) to look at.%s", count, skippedText) },
		f:row {
			f:static_text { title = "Location:" },
			f:edit_field { value = bind 'location', width_in_chars = 40, immediate = true },
		},
		f:static_text { title = "Where the photos were taken, e.g. \"Costa Rica, Guanacaste\". Helps separate look-alikes." },
		f:checkbox { title = "Use each photo's own location fields or GPS instead, when it has them",
			value = bind 'usePhotoLocation' },
		f:checkbox {
			title = tagged > 0
				and string.format("Skip the %d photo(s) already tagged (untick to run the AI on them again)", tagged)
				or "Skip photos this plugin has already tagged (none of these are)",
			value = bind 'skipTagged',
			enabled = tagged > 0,
		},
		f:checkbox {
			title = string.format("Bursts: reuse the first High-confidence ID (%.2f+) for frames taken "
				.. "up to %g s apart", tonumber(prefs.highThreshold) or 0.9, tonumber(prefs.burstGap) or 2),
			value = bind 'reuseBursts',
		},
		f:row {
			f:static_text { title = "AI backend:" },
			f:popup_menu {
				value = bind 'backend',
				items = Settings.backendItems(),
			},
		},
		f:row {
			f:static_text { title = "If BioCLIP isn't sure, ask:", enabled = isBioclip },
			f:popup_menu { value = bind 'fallback', items = Settings.fallbackItems(), enabled = isBioclip },
			f:static_text { title = "below", enabled = isBioclip },
			f:edit_field { value = bind 'fallbackBelow', min = 0, max = 1, precision = 2, width_in_chars = 5,
				enabled = isBioclip },
		},
		f:static_text {
			title = "BioCLIP only. Photos it scores below this, or can only name to genus or family, go to that AI.\n"
				.. (trim(prefs.speciesList or '') ~= ''
					and ("Species list: " .. LrPathUtils.leafName(prefs.speciesList))
					or "No species list set (Plug-in Manager): BioCLIP may suggest species from other continents."),
			height_in_lines = 2,
			enabled = isBioclip,
		},
		f:checkbox { title = "Show live console (the script's output, step by step)",
			value = bind 'showConsole' },
		f:static_text {
			title = string.format("Works on %d photos at a time (Plug-in Manager: At once). Cancel from the progress\n"
				.. "bar at the top left: photos in progress finish, and everything done so far is kept.",
				workerCount(prefs)),
			height_in_lines = 2,
		},
	}

	local action = LrDialogs.presentModalDialog {
		title = "Tag Species with AI",
		contents = contents,
		actionVerb = "Tag",
	}
	if action ~= 'ok' then
		return nil
	end
	prefs.lastLocation = trim(props.location)
	prefs.usePhotoLocation = props.usePhotoLocation
	prefs.skipTagged = props.skipTagged
	prefs.reuseBursts = props.reuseBursts
	prefs.backend = props.backend
	prefs.fallback = props.fallback
	prefs.fallbackBelow = tonumber(props.fallbackBelow) or 0.9
	prefs.showConsole = props.showConsole
	return props
end

---------------------------------------------------------------- main

local function summary(stats, workDir)
	local tagged = stats.high + stats.medium + stats.low
	local lines = {
		string.format("Tagged: %d  (high %d, medium %d, low %d; low ones also have Species > %s)",
			tagged, stats.high, stats.medium, stats.low, CHECK_KEYWORD),
		string.format("No wildlife found: %d", stats.none),
	}
	if stats.reused > 0 then
		lines[#lines + 1] = string.format("Reused from the same burst: %d (no AI call; see \"Identified from\")",
			stats.reused)
	end
	if stats.skippedTagged > 0 then
		lines[#lines + 1] = string.format("Skipped, already tagged: %d", stats.skippedTagged)
	end
	if stats.missing > 0 then
		lines[#lines + 1] = string.format("Skipped, file missing or offline: %d", stats.missing)
	end
	if stats.canceled then
		lines[#lines + 1] = string.format("Canceled: %d photo(s) not started.", stats.notStarted)
	end
	if #stats.failed > 0 then
		lines[#lines + 1] = string.format("\nFailed: %d", #stats.failed)
		for i = 1, math.min(#stats.failed, 8) do
			lines[#lines + 1] = "  " .. stats.failed[i]
		end
		if #stats.failed > 8 then
			lines[#lines + 1] = "  ..."
		end
	end
	if stats.seconds then
		local s = math.floor(stats.seconds + 0.5)
		local text = s >= 3600
			and string.format("%d h %02d m %02d s", math.floor(s / 3600), math.floor(s / 60) % 60, s % 60)
			or string.format("%d m %02d s", math.floor(s / 60), s % 60)
		if stats.processed > 0 then
			text = text .. string.format("  (%.1f s per photo)", stats.seconds / stats.processed)
		end
		lines[#lines + 1] = "\nTotal time: " .. text
	end
	lines[#lines + 1] = "\nPython output: " .. LrPathUtils.child(workDir, 'python.log')
	return table.concat(lines, "\n")
end

local function tagSpecies(context)
	LrDialogs.attachErrorDialogToFunctionContext(context)
	local catalog = LrApplication.activeCatalog()
	local prefs = Settings.get()

	for _, check in ipairs {
		{ prefs.pythonPath, "Python" },
		{ prefs.scriptPath, "species_tagger.py" },
	} do
		if not LrFileUtils.exists(check[1]) then
			LrDialogs.message("AI Species Tagger",
				string.format("Can't find %s at\n%s\n\nSet the path in File > Plug-in Manager.",
					check[2], tostring(check[1])), 'critical')
			return
		end
	end

	-- Real CR2/CR3/DNG files only, each file once (virtual copies share their master's file).
	local candidates, seen = {}, {}
	local notSupported, virtual = 0, 0
	for _, photo in ipairs(catalog:getTargetPhotos()) do
		local path = photo:getRawMetadata('path')
		if photo:getRawMetadata('isVirtualCopy') then
			virtual = virtual + 1
		elseif not path or not SUPPORTED[string.lower(LrPathUtils.extension(path) or '')] then
			notSupported = notSupported + 1
		elseif not seen[path] then
			seen[path] = true
			candidates[#candidates + 1] = { photo = photo, path = path }
		end
	end

	local skippedText = ''
	if notSupported > 0 or virtual > 0 then
		skippedText = string.format("\nIgnoring %d photo(s) that aren't CR2, CR3 or DNG and %d virtual cop(ies).",
			notSupported, virtual)
	end
	if #candidates == 0 then
		LrDialogs.message("AI Species Tagger", "None of the selected photos is a CR2, CR3 or DNG." .. skippedText, 'info')
		return
	end

	-- Two runs at once would tag the same photos twice and share the AI quota. The marker is in
	-- prefs (each menu click loads this file afresh). It only counts while the run keeps
	-- refreshing runAliveAt, so a run that ended without clearing it doesn't block the next.
	-- (While a run's options dialog is open it can't be refreshed, but that dialog is modal, so
	-- no second run can start then.)
	local now = LrDate.currentTime()
	if prefs.runStartedAt and prefs.runAliveAt and now - prefs.runAliveAt < RUN_ALIVE_SECONDS then
		local started = LrDate.timeToUserFormat(prefs.runStartedAt, '%H:%M')
		local answer = LrDialogs.confirm("Another species tagging run is still in progress",
			"It started at " .. started .. ". Wait for its end-of-run message, or cancel it from the "
				.. "progress bar at the top left.\n\nIf it isn't running any more (for example Lightroom "
				.. "quit during a run), choose Start anyway.",
			"Start anyway", "Cancel")
		if answer ~= 'ok' then
			return
		end
	end

	-- Set before the options dialog, so a second click while it's open sees this run. The cleanup
	-- handler clears it on every exit, including Cancel in the dialog.
	local runId = LrDate.currentTime()
	prefs.runStartedAt = runId
	prefs.runAliveAt = runId
	context:addCleanupHandler(function()
		if prefs.runStartedAt == runId then   -- not if a later run took over the marker
			prefs.runStartedAt = nil
			prefs.runAliveAt = nil
		end
	end)
	-- Called from the wait loop; writes prefs at most every 10 s.
	local function stillAlive()
		local t = LrDate.currentTime()
		if prefs.runStartedAt == runId and t - (prefs.runAliveAt or 0) >= 10 then
			prefs.runAliveAt = t
		end
	end

	local tagged = 0
	for _, c in ipairs(candidates) do
		if c.photo:getPropertyForPlugin(_PLUGIN, 'taggedAt') then
			tagged = tagged + 1
		end
	end

	local options = askOptions(context, prefs, #candidates, tagged, skippedText)
	if not options then
		return
	end
	stillAlive()   -- the dialog may have been open for a while
	if options.skipTagged and tagged == #candidates then
		-- Skipping would leave nothing to do; most likely a re-run was wanted.
		local answer = LrDialogs.confirm("All the selected photos are already tagged",
			string.format("Run the AI on the %d photo(s) again? Their species keyword and fields are "
				.. "replaced with the new result.", tagged),
			"Run again", "Cancel")
		if answer ~= 'ok' then
			return
		end
		options.skipTagged = false   -- this run only; the remembered setting is unchanged
	end

	local startedAt = LrDate.currentTime()   -- after the options dialog: time spent working only
	local stats = { high = 0, medium = 0, low = 0, none = 0, skippedTagged = 0, missing = 0,
		reused = 0, notStarted = 0, processed = 0, failed = {}, canceled = false }

	local work = {}
	for _, c in ipairs(candidates) do
		if options.skipTagged and c.photo:getPropertyForPlugin(_PLUGIN, 'taggedAt') then
			stats.skippedTagged = stats.skippedTagged + 1
		elseif not LrFileUtils.exists(c.path) then
			stats.missing = stats.missing + 1
		else
			work[#work + 1] = c
		end
	end

	local workDir = newWorkDir()
	local logPath = LrPathUtils.child(workDir, 'python.log')
	local outDir = LrPathUtils.child(workDir, 'output')   -- crops etc.; the only place flush deletes

	-- The console first: making the keywords below needs catalogue write access, which can wait.
	if options.showConsole and #work > 0 then
		openConsole(workDir, logPath)
		-- Runs on every exit from here, including a Lua error, so the console always closes.
		context:addCleanupHandler(function()
			endConsole(logPath)
		end)
	end

	local keywords = {}
	if #work > 0 then
		keywords.parent = ensureKeyword(catalog, PARENT_KEYWORD, nil, {}, true)
		keywords.check = ensureKeyword(catalog, CHECK_KEYWORD, keywords.parent, {}, false)
	end

	markBursts(work, prefs, options.reuseBursts)

	-- One script run for all the photos. It works on several at once, writes results\<id>.json
	-- for each photo as it finishes (including frames that reuse their burst's ID), and stops
	-- starting new photos once the cancel file exists.
	local pending = {}
	if #work > 0 then
		local resultsDir = LrPathUtils.child(workDir, 'results')
		local cancelPath = LrPathUtils.child(workDir, 'cancel')
		LrFileUtils.createAllDirectories(resultsDir)
		local photos = {}
		for i, c in ipairs(work) do
			local location = options.usePhotoLocation and photoLocation(c.photo) or nil
			if not location or location == '' then
				location = trim(options.location)
			end
			photos[i] = { id = tostring(i), path = c.path, burst = c.burst,
				location = location ~= '' and location or nil }
		end
		local jobsPath = LrPathUtils.child(workDir, 'jobs.json')
		local jf = assert(io.open(jobsPath, 'wb'))
		jf:write(Json.encode {
			results = resultsDir,
			cancel_file = cancelPath,
			-- No threshold, no reuse: the script asks about every frame.
			high_threshold = options.reuseBursts and (tonumber(prefs.highThreshold) or 0.9) or nil,
			photos = photos,
		})
		jf:close()

		local run = startScript(buildCommand(prefs, jobsPath, outDir, logPath))

		-- Lightroom's activity area shows a scope's title but not its caption, so the count goes
		-- in the title, and the scope is replaced whenever the count changes.
		local done, seen, progress = 0, {}, nil
		local function newProgress()
			if progress then
				progress:done()
			end
			local title = stats.canceled
				and string.format("Species: canceling, %d of %d done (photos in progress finish)", done, #work)
				or string.format("Species: %d of %d done", done, #work)
			progress = LrProgressScope { title = title, functionContext = context }
			progress:setCancelable(not stats.canceled)
			progress:setPortionComplete(done, #work)
		end

		-- Picks up result files the script has written since the last look, stopping once
		-- WRITE_EVERY are waiting to be saved. Returns (found any, stopped with more left).
		-- Collecting everything at once let a fast run (BioCLIP, burst reuse) outpace the
		-- catalogue: each save took longer, so the next batch was bigger, until one save of
		-- ~1,500 photos held Lightroom for minutes.
		local function collect()
			local found = false
			for entry in LrFileUtils.directoryEntries(resultsDir) do
				local id = string.match(LrPathUtils.leafName(entry), '^(%d+)%.json$')
				if id and not seen[id] and #pending >= WRITE_EVERY then
					return found, true
				end
				if id and not seen[id] then
					seen[id] = true
					found = true
					done = done + 1
					local c = work[tonumber(id)]
					local record, err = readResult(entry)
					if c and record then
						local r = record.result
						if record.reused then
							stats.reused = stats.reused + 1
							logger:info(string.format('%s: %s, reused from %s', fileName(c.path),
								tostring(r.common_name), tostring(record.identified_from)))
						else
							logger:info(string.format('%s: %s (%s) %.2f', fileName(c.path),
								tostring(r.common_name), tostring(r.scientific_name), tonumber(r.confidence) or 0))
						end
						pending[#pending + 1] = { photo = c.photo, path = c.path, record = record,
							-- The script lists the files it wrote for this photo (names are made
							-- unique when two photos share a file name).
							files = not record.reused and type(record.files) == 'table' and record.files or nil }
					elseif c then
						logger:warn(fileName(c.path) .. ': ' .. tostring(err))
						stats.failed[#stats.failed + 1] = fileName(c.path) .. ": " .. tostring(err)
					end
				end
			end
			return found, false
		end

		newProgress()
		while true do
			-- Read before collecting, so results written just before the script exits are kept.
			local finished = run.finished
			stillAlive()
			local changed, more = collect()
			if not stats.canceled and progress:isCanceled() then
				stats.canceled = true
				local cf = io.open(cancelPath, 'wb')
				if cf then
					cf:close()
				end
				logger:info('Canceled: photos in progress finish, no new ones start')
				changed = true
			end
			if #pending >= WRITE_EVERY or (finished and #pending > 0) then
				flush(catalog, pending, keywords, prefs, stats, outDir)
			end
			if finished and not more then
				break
			end
			if changed then
				newProgress()
			end
			if not more then   -- results already waiting: save the next batch straight away
				LrTasks.sleep(0.25)
			end
		end
		progress:done()
		stats.processed = done

		for i, c in ipairs(work) do
			if not seen[tostring(i)] then
				if stats.canceled then
					stats.notStarted = stats.notStarted + 1
				else
					-- e.g. the script stopped after a bad API key, or didn't start at all
					stats.failed[#stats.failed + 1] = string.format(
						"%s: not done, the script stopped early (exit code %s); see the Python output",
						fileName(c.path), tostring(run.exitCode))
				end
			end
		end
	end
	flush(catalog, pending, keywords, prefs, stats, outDir)
	if #work > 0 then
		stats.seconds = LrDate.currentTime() - startedAt
		logger:info(string.format('Run took %.0f s for %d photo(s)', stats.seconds, stats.processed))
	end

	if options.showConsole and #work > 0 then
		endConsole(logPath)   -- now, not after the dialog below is dismissed
	end
	LrDialogs.message("AI Species Tagger", summary(stats, workDir), 'info')
end

LrFunctionContext.postAsyncTaskWithContext('AISpeciesTagger', tagSpecies)
