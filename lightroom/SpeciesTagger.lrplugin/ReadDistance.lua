-- Library > Plug-in Extras > Read Subject Distance: fills the Subject distance and Distance band
-- fields for the selected photos, from EXIF or (Canon raws) the maker notes via
-- focus_distance.py. No AI call, so it's quick.

local LrApplication = import 'LrApplication'
local LrDialogs = import 'LrDialogs'
local LrFunctionContext = import 'LrFunctionContext'
local LrProgressScope = import 'LrProgressScope'
local LrTasks = import 'LrTasks'

local SubjectDistance = require 'SubjectDistance'

local BATCH = 500   -- photos per write transaction

LrTasks.startAsyncTask(function()
	LrFunctionContext.callWithContext("Read subject distance", function(context)
		LrDialogs.attachErrorDialogToFunctionContext(context)
		local catalog = LrApplication.activeCatalog()
		local photos = catalog:getTargetPhotos()
		local progress = LrProgressScope { title = "Reading subject distance", functionContext = context }

		local found, missing = 0, 0
		for first = 1, #photos, BATCH do
			if progress:isCanceled() then
				break
			end
			local batch = {}
			for i = first, math.min(first + BATCH - 1, #photos) do
				batch[#batch + 1] = photos[i]
			end
			local distances = SubjectDistance.readMany(batch)
			for _, d in ipairs(distances) do
				if d.band then
					found = found + 1
				else
					missing = missing + 1
				end
			end
			catalog:withWriteAccessDo("Read subject distance", function()
				for i, photo in ipairs(batch) do
					SubjectDistance.set(photo, distances[i])
				end
			end, { timeout = 60 })
			progress:setPortionComplete(math.min(first + BATCH - 1, #photos), #photos)
		end
		progress:done()

		LrDialogs.message("AI Species Tagger",
			string.format("Subject distance set on %d photo(s).%s", found,
				missing > 0 and string.format("\n%d had no subject distance to read (not a Canon raw, or the lens didn't report one).", missing) or ''),
			'info')
	end)
end)
