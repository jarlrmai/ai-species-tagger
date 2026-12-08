-- Plugin preferences with defaults. The plugin lives in <repo>/lightroom/SpeciesTagger.lrplugin,
-- so by default the Python script and venv are found two folders up.

local LrPathUtils = import 'LrPathUtils'
local LrPrefs = import 'LrPrefs'

local Settings = {}

-- The script's --backend values, in menu order.
local BACKEND_LIST = {
	{ title = "Claude subscription (Claude Code CLI)", value = 'claude-cli' },
	{ title = "Claude API key (ANTHROPIC_API_KEY)", value = 'api' },
	{ title = "Google Gemini API key (GEMINI_API_KEY)", value = 'gemini' },
	{ title = "BioCLIP 2 on this PC (free, no AI service)", value = 'bioclip' },
}
Settings.BACKENDS = {}
for _, b in ipairs(BACKEND_LIST) do
	Settings.BACKENDS[b.value] = true
end

function Settings.backendItems()
	local items = {}
	for i, b in ipairs(BACKEND_LIST) do
		items[i] = { title = b.title, value = b.value }
	end
	return items
end

-- Choices for BioCLIP's AI fallback: none, or one of the AI backends.
function Settings.fallbackItems()
	local items = { { title = "None (always use BioCLIP's answer)", value = '' } }
	for _, b in ipairs(BACKEND_LIST) do
		if b.value ~= 'bioclip' then
			items[#items + 1] = { title = b.title, value = b.value }
		end
	end
	return items
end

local function repoRoot()
	return LrPathUtils.parent(LrPathUtils.parent(_PLUGIN.path))
end

function Settings.defaults()
	local root = repoRoot()
	return {
		pythonPath = LrPathUtils.child(LrPathUtils.child(LrPathUtils.child(root, '.venv'), 'Scripts'), 'python.exe'),
		scriptPath = LrPathUtils.child(root, 'species_tagger.py'),
		backend = 'claude-cli',     -- 'claude-cli' (Claude subscription), 'api' (ANTHROPIC_API_KEY)
		                            -- 'gemini' (GEMINI_API_KEY) or 'bioclip' (local model)
		model = '',                 -- blank: the script's default for the backend
		claudePath = '',            -- blank: claude on PATH, then the VS Code extension's copy
		speciesList = '',           -- bioclip: CSV of species to limit answers to (make_species_list.py)
		fallback = '',              -- bioclip: AI backend to ask when BioCLIP isn't sure ('' = none)
		fallbackBelow = 0.9,        -- bioclip: ask the fallback below this score (or above species rank)
		workers = 4,                -- photos worked on at once
		checkThreshold = 0.7,       -- below this confidence the photo also gets Species > _check
		highThreshold = 0.9,        -- at or above this the confidence band is "high"
		skipTagged = true,
		reuseBursts = true,         -- frames of one burst reuse the first High-confidence ID
		burstGap = 2,               -- seconds: frames at most this far apart are one burst
		burstMaxSpan = 10,          -- seconds: a burst longer than this is split, to re-check
		distanceInState = false,   -- also write subject distance into IPTC State, so Lightroom can sort by it
		showConsole = false,        -- open a PowerShell window following the script's output
		lastLocation = '',
	}
end

-- The plugin's prefs, with any missing value filled from the defaults.
function Settings.get()
	local prefs = LrPrefs.prefsForPlugin()
	for k, v in pairs(Settings.defaults()) do
		if prefs[k] == nil then
			prefs[k] = v
		end
	end
	return prefs
end

function Settings.resetPaths()
	local prefs = LrPrefs.prefsForPlugin()
	local d = Settings.defaults()
	prefs.pythonPath = d.pythonPath
	prefs.scriptPath = d.scriptPath
end

return Settings
