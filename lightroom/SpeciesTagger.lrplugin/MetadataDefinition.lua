-- Custom metadata fields stored in the catalogue for each tagged photo.
-- Bump schemaVersion whenever a field is added, removed or changed, or Lightroom ignores it.

return {
	-- 2: identifiedFrom; 3: notes and alternatives editable (so they can be copied); 4: group;
	-- 5: subjectDistance, distanceBand; 6: distance bands suited to birds; 7: no require;
	-- 8: subjectDistance as text, band values start with a letter (fixes load)
	schemaVersion = 8,

	metadataFieldsForPhotos = {
		{ id = 'commonName', title = "Species", dataType = 'string',
		  searchable = true, browsable = true, readOnly = true },
		{ id = 'scientificName', title = "Scientific name", dataType = 'string',
		  searchable = true, browsable = true, readOnly = true },
		-- Everyday group (Owls, Warblers, Waders...), for smart collections and the Library filter.
		{ id = 'group', title = "Group", dataType = 'string',
		  searchable = true, browsable = true, readOnly = true },
		{ id = 'rank', title = "Rank", dataType = 'string',
		  searchable = true, browsable = true, readOnly = true },
		{ id = 'confidence', title = "Confidence", dataType = 'string',
		  searchable = true, readOnly = true },
		-- An enum so smart collections can pick "Confidence band is Low".
		{ id = 'confidenceBand', title = "Confidence band", dataType = 'enum',
		  searchable = true, browsable = true, readOnly = true,
		  values = {
			  { value = nil, title = "Not tagged" },
			  { value = 'high', title = "High" },
			  { value = 'medium', title = "Medium" },
			  { value = 'low', title = "Low" },
			  { value = 'none', title = "No wildlife found" },
		  } },
		-- Not read-only: Lightroom only lets you select and copy text from an editable field.
		-- Edits here are harmless (the plugin never reads these back) and are replaced on retag.
		{ id = 'notes', title = "AI notes", dataType = 'string', searchable = true },
		{ id = 'alternatives', title = "Alternatives", dataType = 'string', searchable = true },
		-- From EXIF (SubjectDistance.lua). Text, like confidence: plugin fields can only be string,
		-- enum or url ('number' stops the plugin loading). Lightroom can't sort by plugin fields,
		-- so the band is the nearest thing for browsing.
		{ id = 'subjectDistance', title = "Subject distance (m)", dataType = 'string',
		  searchable = true, readOnly = true },
		{ id = 'distanceBand', title = "Distance band", dataType = 'enum',
		  searchable = true, browsable = true, readOnly = true,
		  -- Plain values only: Lightroom loads this file where it can't require other files.
		  -- Keep in step with BANDS in SubjectDistance.lua.
		  values = {
			  { value = nil, title = "Not read" },
			  { value = 'm00to05', title = "Under 5 m" },
			  { value = 'm05to10', title = "5-10 m" },
			  { value = 'm10to20', title = "10-20 m" },
			  { value = 'm20to30', title = "20-30 m" },
			  { value = 'm30to50', title = "30-50 m" },
			  { value = 'm50plus', title = "50 m or more" },
			  { value = 'infinity', title = "Infinity" },
		  } },
		{ id = 'location', title = "Location used", dataType = 'string', searchable = true, readOnly = true },
		{ id = 'focusSource', title = "Crop centred on", dataType = 'string', readOnly = true },
		-- Set when the ID was reused from another frame of the same burst (no AI call of its own).
		{ id = 'identifiedFrom', title = "Identified from", dataType = 'string',
		  searchable = true, readOnly = true },
		{ id = 'model', title = "Model", dataType = 'string', searchable = true, readOnly = true },
		{ id = 'taggedAt', title = "Tagged at", dataType = 'string', searchable = true, readOnly = true },
	},
}
