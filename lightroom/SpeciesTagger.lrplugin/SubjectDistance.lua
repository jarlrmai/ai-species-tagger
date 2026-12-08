-- Subject distance, copied into plugin fields so smart collections and the Library Filter can use
-- it (Lightroom has no built-in rule or sort for it, and plugins can't add a sort order).
--
-- Lightroom only knows a subject distance when the file has the EXIF tag, which Canon raws don't
-- (DxO's DNGs do). For the rest, focus_distance.py reads Canon's focus distance from the maker
-- notes, the same value DxO copies into the tag.

local LrFileUtils = import 'LrFileUtils'
local LrLogger = import 'LrLogger'
local LrPathUtils = import 'LrPathUtils'
local LrTasks = import 'LrTasks'

local Json = require 'Json'
local Settings = require 'Settings'

local logger = LrLogger('SpeciesTagger')

local M = {}

-- Upper bounds in metres. The values and titles are repeated in MetadataDefinition.lua: keep
-- them in step.
M.BANDS = {
	{ value = 'm00to05', title = "Under 5 m", max = 5 },
	{ value = 'm05to10', title = "5-10 m", max = 10 },
	{ value = 'm10to20', title = "10-20 m", max = 20 },
	{ value = 'm20to30', title = "20-30 m", max = 30 },
	{ value = 'm30to50', title = "30-50 m", max = 50 },
	{ value = 'm50plus', title = "50 m or more", max = math.huge },
	{ value = 'infinity', title = "Infinity" },
}

-- File types focus_distance.py reads.
local RAW = { cr2 = true, cr3 = true, dng = true }

-- Metres (math.huge for infinity) to (metres or nil, band or nil).
local function result(num)
	if num == nil then
		return nil, nil
	elseif num == math.huge then
		return nil, 'infinity'
	end
	num = math.floor(num * 100 + 0.5) / 100
	for _, b in ipairs(M.BANDS) do
		if b.max and num < b.max then
			return num, b.value
		end
	end
	return nil, nil
end

-- Lightroom's value, formatted like "3.98 m" (decimal comma in some locales), or infinity.
-- Returns metres (math.huge for infinity) or nil.
local function fromLightroom(photo)
	local ok, text = LrTasks.pcall(function()
		return photo:getFormattedMetadata('subjectDistance')
	end)
	if not ok or type(text) ~= 'string' or text == '' then
		return nil
	end
	local lower = string.lower(text)
	if lower:find('inf') or text:find('\226\136\158') then   -- "infinity" or the ∞ sign
		return math.huge
	end
	local digits = (text:match('%d[%d.,]*') or ''):gsub(',', '.')
	local num = tonumber(digits)
	if not num then
		return nil
	end
	if lower:find('ft') or lower:find('feet') then
		num = num * 0.3048
	elseif lower:find('cm') then
		num = num / 100
	elseif lower:find('mm') then
		num = num / 1000
	end
	return num
end

-- As in TagSpecies.lua: one argument for cmd.exe and Python's argv parsing.
local function quoteArg(s)
	s = string.gsub(s or '', '["%%\r\n]', '')
	s = string.gsub(s, '\\+$', '')
	return '"' .. s .. '"'
end

-- Runs focus_distance.py once for all the paths. Returns { [path] = metres or math.huge }.
local function fromMakerNotes(paths)
	local found = {}
	if #paths == 0 then
		return found
	end
	local prefs = Settings.get()
	local script = LrPathUtils.child(LrPathUtils.parent(prefs.scriptPath), 'focus_distance.py')
	if not LrFileUtils.exists(prefs.pythonPath) or not LrFileUtils.exists(script) then
		logger:warn("Can't read focus distances: no Python or focus_distance.py at " .. tostring(script))
		return found
	end

	-- Paths go in a UTF-8 file: a long selection won't fit on a command line, and cmd.exe can
	-- mangle non-ASCII characters.
	local base = LrPathUtils.child(LrPathUtils.getStandardFilePath('temp'),
		'AISpeciesTagger-distance-' .. tostring(math.random(1e9)))
	local listPath, outPath, logPath = base .. '.txt', base .. '.json', base .. '.log'
	local f = io.open(listPath, 'wb')
	if not f then
		logger:warn("Couldn't write " .. listPath)
		return found
	end
	f:write(table.concat(paths, '\n'), '\n')
	f:close()

	local cmd = table.concat({ quoteArg(prefs.pythonPath), quoteArg(script),
		'--list', quoteArg(listPath), '--out', quoteArg(outPath) }, ' ')
		.. ' > ' .. quoteArg(logPath) .. ' 2>&1'
	if WIN_ENV then
		cmd = '"' .. cmd .. '"'   -- cmd /c strips the outer quotes of a line that starts with one
	end
	local ok, code = LrTasks.pcall(LrTasks.execute, cmd)
	if not ok or code ~= 0 then
		logger:warn('focus_distance.py failed (' .. tostring(code) .. '): '
			.. tostring(LrFileUtils.exists(logPath) and LrFileUtils.readFile(logPath)))
	elseif LrFileUtils.exists(outPath) then
		local decoded, data = pcall(Json.decode, LrFileUtils.readFile(outPath))
		if decoded and type(data) == 'table' then
			for path, v in pairs(data) do
				if v == 'inf' then
					found[path] = math.huge
				elseif type(v) == 'number' then
					found[path] = v
				end
			end
		else
			logger:warn("Couldn't read " .. outPath .. ': ' .. tostring(data))
		end
	end
	for _, p in ipairs { listPath, outPath, logPath } do
		LrTasks.pcall(LrFileUtils.delete, p)
	end
	return found
end

-- Reads every photo's distance. Returns a list in the same order: { metres = , band = }, both
-- nil when there's none. Call outside a write transaction (it may run Python).
function M.readMany(photos)
	local out, paths, waiting = {}, {}, {}
	for i, photo in ipairs(photos) do
		local num = fromLightroom(photo)
		if num then
			local metres, band = result(num)
			out[i] = { metres = metres, band = band }
		else
			out[i] = {}
			local path = photo:getRawMetadata('path')
			if path and RAW[string.lower(LrPathUtils.extension(path) or '')] then
				if not waiting[path] then
					waiting[path] = {}
					paths[#paths + 1] = path
				end
				table.insert(waiting[path], i)
			end
		end
	end
	local found = fromMakerNotes(paths)
	for path, indexes in pairs(waiting) do
		local metres, band = result(found[path])
		for _, i in ipairs(indexes) do
			out[i] = { metres = metres, band = band }
		end
	end
	return out
end

-- The State text for sorting: zero-padded so it sorts as text ("005.3 m" before "012.4 m"), and
-- "Infinity" sorts after every number.
local function stateText(d)
	if d.band == 'infinity' then
		return "Infinity"
	elseif d.metres then
		return string.format('%05.1f m', math.min(d.metres, 999.9))
	end
	return nil
end

-- True if a State value is one this plugin wrote (so not a real place).
function M.isDistanceState(s)
	return s ~= nil and (s:match('^%d%d%d%.%d m$') ~= nil or s == "Infinity")
end

-- Call inside a write transaction, with a value from M.readMany.
function M.set(photo, d)
	-- Stored as text (plugin fields can't be numbers), e.g. "12.4".
	photo:setPropertyForPlugin(_PLUGIN, 'subjectDistance', d.metres and string.format('%.1f', d.metres) or nil)
	photo:setPropertyForPlugin(_PLUGIN, 'distanceBand', d.band)

	-- Lightroom can only sort by its own fields, so optionally put the distance in State too.
	if Settings.get().distanceInState then
		local text = stateText(d)
		local current = photo:getFormattedMetadata('stateProvince')
		if text then
			if current ~= text then
				photo:setRawMetadata('stateProvince', text)
			end
		elseif M.isDistanceState(current) then
			photo:setRawMetadata('stateProvince', '')   -- clear a stale distance, never a real place
		end
	end
end

return M
