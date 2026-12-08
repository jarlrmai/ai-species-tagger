# AI Species Tagger for Lightroom Classic

A Lightroom Classic plugin that identifies the wildlife in your photos with Claude (or Google Gemini) and tags it
in the catalogue. For each selected Canon CR3 or CR2 (or DNG, e.g. from DxO PureRAW), it crops around the in-focus AF point, sends the crop
and the full frame to Claude, and adds a **Species > \<common name\>** keyword plus searchable
fields: scientific name, confidence, field-mark notes, alternatives and more.

Status: early version, Windows only. Tested end to end against a stubbed Lightroom SDK; first
runs in real Lightroom may still turn up rough edges.

## Setup (Windows)

1. Install Python 3.12 from python.org or `winget install Python.Python.3.12`.
2. In this folder:
   ```
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   ```
3. Install the plugin: in Lightroom Classic, **File > Plug-in Manager > Add**, and pick
   `lightroom\SpeciesTagger.lrplugin`. Leave the plugin inside this repo: by default it finds
   `species_tagger.py` and `.venv\Scripts\python.exe` two folders up.
4. Pick how the AI is called, in the Plug-in Manager (or per run in the tag dialog):
   - **Claude subscription** (the plugin's default, no API key): runs Claude Code (`claude -p`)
     under your signed-in Claude plan and counts toward its usage limits. It uses `claude` from
     PATH, otherwise the copy bundled with the VS Code extension, or the path set in the Plug-in
     Manager.
   - **API key** (faster for big batches), from console.anthropic.com:
     ```
     setx ANTHROPIC_API_KEY "sk-ant-..."
     ```
     Then restart Lightroom so it picks up the variable.
   - **Google Gemini** (free tier available): get a key at aistudio.google.com, then
     ```
     setx GEMINI_API_KEY "..."
     ```
     and restart Lightroom. The script tries `gemini-3.6-flash`, then `gemini-3.8-flash`, moving
     on when a model is overloaded, times out or has been retired. 3.6 goes first because the
     newest models are often busy on the free tier. If both are busy the photo fails; run it again
     later. The faster Flash-Lite models aren't used: one gave a confidently wrong species in
     testing. A model in the plugin's Model field (or
     `--model`) replaces the list. To see the models your key can use:
     `python -c "from google import genai; [print(m.name) for m in genai.Client().models.list()]"` On the free tier, Google may use what you send (crops, full frame,
     location) to improve its products, and there are per-minute and daily limits. The script
     waits and retries when it hits a per-minute limit, and stops the batch when the daily quota
     runs out.
   - **BioCLIP 2 on this PC** (experimental; free, no key, nothing leaves the machine): an open
     model from the Imageomics Institute that scores the photo against ~870k taxa. Install the
     extras (the first run then downloads ~4 GB to the Hugging Face cache):
     ```
     pip install torch torchvision --index-url https://download.pytorch.org/whl/cu128
     pip install -r requirements-bioclip.txt
     ```
     Leave out the `--index-url` for a PC without an NVIDIA GPU; the CPU is slower but works.
     A run spends ~10 s loading the model, then well under a second per photo.

     BioCLIP doesn't read the location, so give it a **species list** for the region (Plug-in
     Manager: Species list, or `--species-list`). Make one per trip from iNaturalist
     research-grade records, which sends the place name to iNaturalist:
     ```
     python make_species_list.py --place "Costa Rica" --taxon Aves -o costa_rica_birds.csv
     ```
     On `1J2A2741.CR3`, with no list it said Hoffmann's Woodpecker at only 0.56 (Golden-fronted
     at 0.38); with the Costa Rica list, Hoffmann's at 0.99.

     A list can have two optional columns, which you add by hand (`make_species_list.py`
     doesn't write them; see `species_lists/uk_wildlife.csv`):
     - `bioclip_name`: the scientific name BioCLIP knows a species by, for the names it prints
       as left out at the start of a run. These are genera renamed since its training data whose
       common name changed too (Greater Whitethroat: `Curruca communis`, BioCLIP's
       `Sylvia communis`, "Common whitethroat"). A species left out can never be the answer:
       until this was set, every Greater Whitethroat came out as Lesser.
     - `lookalike`: species with the same value (e.g. `whitethroat` on both whitethroats, or
       `asio owl` on Short-eared and Long-eared Owl) are ones BioCLIP mixes up even on clear
       photos, often with a high score. When it names one,
       the photo always goes to the AI fallback, told which look-alikes to decide between. With
       no fallback, BioCLIP's answer is kept with its confidence cut to 0.49, so it's flagged
       Low (`_check`) and not reused across a burst.

     How it differs from the AI backends:
     - Notes list the top scores, with no field marks.
     - It always names something, even when there's no animal in the photo.
     - A species that isn't on the list (a vagrant, or one of the few names it can't match to
       its own taxonomy, which it prints at the start) can't be the answer. The nearest species
       on the list gets the tag, often with a high score.
     - Its scores are a classifier's probabilities, not a model's stated confidence. They run
       high once a list is applied, so the plugin's High and Flag thresholds mean something
       different from the AI backends.
     - When no single species reaches 0.5, it tags the genus ("Melanerpes sp.") or the family.
       Its confidence is then the best species' score, under 0.5, not the genus or family total,
       so the photo is flagged Low (`_check`), isn't reused across a burst, and goes to the AI
       fallback if one is set. The notes give the genus or family total.

     **AI fallback** (Plug-in Manager: AI fallback, or `--fallback api|claude-cli|gemini`): when
     BioCLIP's score is below 0.9 (`--fallback-below`), or it can only name a genus or family,
     the photo goes to that AI as well. The AI is given BioCLIP's top guesses as a hint and
     answers as usual, with field marks. Easy photos stay free and local; only the uncertain ones
     use the AI. The Model setting then picks the fallback's model. If the AI call fails, the
     photo keeps BioCLIP's answer. If the failure would repeat (bad key, quota used up), the
     fallback is turned off for the rest of the run. With a species list BioCLIP's scores run
     high, so fewer photos reach the AI; raise the threshold if you want more checked.

ExifTool is **not** required: CR3s are parsed directly in `cr3.py`, CR2s in `cr2.py` and DNGs in `dng.py`.

## Use

Select photos, then **Library > Plug-in Extras > Tag Species with AI...** (or the File menu,
which also works in Develop). The dialog asks for:

- **Location**, e.g. "Costa Rica, Guanacaste". Each photo's own IPTC location fields or GPS are
  used first when it has them; what you type is the fallback. Location matters a lot with
  look-alikes: on `1J2A2741.CR3`, without one the answer was Golden-fronted Woodpecker at 0.72;
  with it, Hoffmann's Woodpecker at 0.92.
- whether to **skip photos already tagged**. The dialog says how many of the selection are. Untick
  it to run the AI on them again, e.g. with another backend or a species list: the new result
  replaces the old keyword and fields. If every selected photo is already tagged, it asks
  whether to run them again rather than doing nothing.
- whether to **reuse IDs within a burst** (on by default). Photos are processed in capture order,
  and consecutive frames from the same camera body taken at most 2 s apart count as one burst
  (split after 10 s, so long sequences are re-checked). The first frame is identified; if the
  answer is a High-confidence wildlife ID (0.9+ by default), the rest of the burst gets the same
  ID with no AI call, and its **Identified from** field names the source frame. A lower-confidence
  answer, "no wildlife" or a failure means the next frame is asked instead. The gap and span are
  `burstGap` and `burstMaxSpan` in `Settings.lua`.
- the **AI backend**

- **Show live console**: opens a PowerShell window that follows the script's output as it runs:
  AF point, crop, which model is being asked, a "still waiting" line every 10 seconds of silence,
  the model's thought summaries as they arrive (Gemini), then the result or the full error.
  Each photo's heading shows the time since the run started, and a bar pinned at the top shows
  the counts so far (done, ok, reused, failed) and a running clock. At the end it lists the
  species found, with how many photos each. It closes by itself 10 seconds after the run ends,
  whether it succeeded or failed.

Files other than CR2, CR3 and DNG, virtual copies and offline files are skipped. One run of the script
handles all the photos, working on 4 at a time (**At once** in Plug-in Manager; 1 to 8). Bursts
run in parallel, but frames within a burst wait for each other, so a burst's reuse still works.
With the API backend and Sonnet, 79 photos took about 6 to 7 minutes one at a time; at 4 at once
expect a quarter of that. A new API account has low rate limits: the script waits and retries
when the API says it's busy, so a run never fails for that, but if it slows down, lower
**At once**. In the console, each line carries the photo's name, e.g. `[1J2A2741]`.

Progress shows in Lightroom's activity area at the top left, as "Species: 12 of 79 done".
**Cancel** with the × there; photos in progress finish, no new ones start, and everything done
so far is kept.

## What it writes

For each photo, straight into the catalogue (no XMP sidecars):

- the keyword **Species > \<common name\>**, created if needed, with the scientific name as its
  synonym
- **Species > _check** as well, when the confidence is below the "flag below" threshold (0.7)
- plugin fields: species, scientific name, group, rank, confidence, confidence band
  (high/medium/low/no wildlife), notes, alternatives, location used, crop source, model and time.
  The group is an everyday one (Owls, Warblers, Tits, Waders, Wildfowl, Butterflies...), from the
  species' family as BioCLIP or the AI gives it, so Barn Owl and Long-eared Owl are both Owls.
  It's browsable and works in smart collections ("Group is Owls"). The table is in
  `species_groups.py`; photos tagged before it existed have no group until they're tagged again.
  Notes and alternatives are editable fields only so their text can be selected and copied.
  The AI backends' notes give the field marks, and say so when the subject is visibly pooping,
  so you can find those shots by searching the notes.
  When BioCLIP's own answer is kept, "location used" holds the species list's file name (e.g.
  `uk_wildlife.csv`) instead, since BioCLIP ignores the location; it is blank with no list.
  They're shown in the **AI Species** Metadata panel preset, and confidence band works in smart
  collections, e.g. "Confidence band is Low" to review the uncertain ones. Lightroom limits a
  searchable field to 511 bytes, so longer text (usually the notes) is cut to fit and ends in
  "…".

**Subject distance:** Lightroom can't filter or sort by the EXIF subject distance, and plugins
can't add a sort order. To get as close as possible, the plugin copies it into two fields, both in
the AI Species panel:
- **Subject distance (m)**, e.g. "12.4". Lightroom only lets plugin fields hold text, so smart
  collections can't compare it as a number; use the band for ranges
- **Distance band** (Under 5 m, 5-10 m, 10-20 m, 20-30 m, 30-50 m, 50 m or more, Infinity), which
  you can pick in smart collections and click through in the Library Filter's Metadata columns

Tagging fills them. To fill them for other photos (already tagged, or any file type, with no AI
call), select the photos and choose **Library > Plug-in Extras > Read Subject Distance**.

Canon CR2 and CR3 files have no EXIF subject distance, so Lightroom shows none for them. For
those, `focus_distance.py` reads the focus distance Canon keeps in its maker notes (the upper end
of the range the lens reports, the same value DxO PureRAW writes into a DNG's subject distance).
It reads only the files' metadata, so it's quick. Photos with neither are left blank. The value
comes from the lens's focus position, so treat it as approximate, especially at long range.

**Sorting by distance:** Lightroom's Sort menu only offers its own fields. If you tick **Write
subject distance into State** in File > Plug-in Manager, the plugin also writes the distance into
the photo's IPTC State/Province, zero-padded so it sorts correctly ("005.3 m", "012.4 m", then
"Infinity"), and **Sort > State** then sorts by distance, in smart collections too. This
overwrites any real State, and the value goes out with exported metadata unless the export strips
location info. The tagger knows these values aren't places and doesn't send them to the AI as the
location. If a photo has no distance, a distance the plugin wrote earlier is cleared, but a real
State is left alone. It's off by default; after turning it on, run Read Subject Distance on the
photos.

If you tag a photo again, the previous species keyword and `_check` are replaced. Keywords you
added yourself are left alone. Results are saved to the catalogue every 10 photos, and each save
is one Undo step.

Thresholds, paths, model and backend are set in **File > Plug-in Manager**.

**Logs:** `%LOCALAPPDATA%\Adobe\Lightroom\Logs\LrClassicLogs\SpeciesTagger.log` (commands run,
results) and `%TEMP%\AISpeciesTagger\run-<date-time>\python.log` (the script's output; each run
gets its own folder and the latest five are kept). The end-of-run message gives the exact path.
A photo's crop and previews in the run's `output` folder are deleted once its result is in the
catalogue, except for Low-confidence and failed photos, so you can see what the AI was shown.

## How it works

The plugin writes a job file listing the photos (each with its location and burst), runs
`species_tagger.py --jobs` once with `--no-sidecar`, and picks up the one-JSON-file-per-photo
results as they appear, writing them to the catalogue every 10 photos.

**Focus point.** Canon stores AF data in maker-note tag `0x0026` (AFInfo2) inside the CR3's
`CMT3` box: the size and position of each AF area relative to the frame centre, plus bitmasks of
the points that were in focus and the points that were selected. The script takes the in-focus
points (or the selected ones if none achieved focus) and centres a square crop on them. With no AF
data, it falls back to the centre.

**DNG.** The largest embedded JPEG preview is used (DxO PureRAW embeds a full-size one). DNG
converters such as DxO PureRAW and Adobe DNG Converter keep the camera's original maker notes in
the DNG's private data, so for Canon the same AF data is read from there. Checked on a DxO PureRAW
5 DNG from the R5: the AF point lands on the eye, as in the CR3. DNGs from other makes get a
centre crop.

**CR2.** Canon DSLR raws (e.g. the 80D) are TIFF files: IFD0 holds the full-size JPEG, and the
Canon maker notes in the EXIF IFD hold the same AFInfo2 tag as a CR3. Checked on an 80D CR2 shot
with the centre point, which lands on the bird; an off-centre point has not been checked yet, so
the Y direction on DSLRs is unconfirmed.

On the R5, a positive Y position means up. This was checked on `1J2A3101.CR3`: the in-focus
Eye Detection AF point lands on the dove's eye. Other Canon bodies may differ.

The crop and a downscaled full frame both go to Claude. The crop gives detail and the full frame
shows the whole animal, which matters when AF was on the eye. The capture date from the file goes
along with the location, so range and season can separate look-alikes.

## Command-line use (without Lightroom)

`species_tagger.py` also works on its own and writes XMP sidecars instead:

```
python species_tagger.py 1J2A3101.CR3 --no-ai    # check the crop first, no AI call
python species_tagger.py 1J2A3101.CR3 --backend claude-cli   # using your Claude subscription
python species_tagger.py 1J2A3101.CR3 --backend gemini       # using GEMINI_API_KEY
python species_tagger.py 1J2A3101.CR3            # identify via API key + write 1J2A3101.xmp
python species_tagger.py D:\Photos\Birds --location "Costa Rica"   # every CR2, CR3 and DNG in a folder
```

On the command line the default backend is the Claude API key; add `--backend claude-cli` to use
your subscription, or `--backend gemini` for Google Gemini.

To compare backends on the same photos, run each with `--dry-run` and its own `--out` folder,
then compare the JSON files.

Options: `--location TEXT` where you shot. `--crop-scale 0.5` sets the crop size as a fraction of
the short edge. `--dry-run` (or `--no-sidecar`) calls the AI but writes no sidecar. `--out DIR`
sets where crops and JSON go. `--workers N` sets how many photos are worked on at once (default
4). `--result-json FILE` writes the outcome for a single photo to one JSON file, even when it
fails. `--jobs FILE` takes the photos from a job file instead (the plugin uses this).
`--model`, `--claude-path` as in the plugin settings.

| File | What |
|---|---|
| `output/<name>_crop.jpg` | full-resolution crop around the focus point |
| `output/<name>_af.jpg` | small full frame: AF box in red, crop in yellow |
| `output/<name>.json` | the raw AI result |
| `<name>.xmp` (beside the CR3 or CR2) | keywords + species fields |

The sidecar gets `dc:subject` keywords (common and scientific name), `lr:hierarchicalSubject`
`Species|<common name>`, and `aitag:*` fields (names, group, rank, confidence, notes, alternatives,
model, time). An existing sidecar is merged into, and the original is copied once to
`<name>.xmp.bak`. The raw file itself is never modified. No sidecar is written
for a DNG: Lightroom reads a DNG's metadata from inside the file and ignores sidecars.

**Don't use sidecar mode on photos in a Lightroom catalogue; use the plugin.** Lightroom treats
its catalogue as the master copy. **Metadata > Read Metadata from Files** replaces the catalogue's
metadata with the sidecar's, which can wipe ratings, keywords and edits if the sidecar was created
by this script or is out of date. Lightroom saving metadata later overwrites the sidecar and drops
the AI keywords.

## Known limits

- CR2, CR3 and DNG only; AF points for Canon only. Checked on the Canon R5 (CR3) and 80D (CR2, centre point only). Mirrored EXIF orientations (2, 4, 5, 7) are
  ignored.
- The plugin is Windows only. Paths containing non-ASCII characters may not survive Lightroom's
  `LrTasks.execute`.
- The command-line tool doesn't read GPS from the file (the sample files have none); use
  `--location`. The plugin uses the catalogue's GPS and location fields.
