"""Local species ID with BioCLIP 2 (https://huggingface.co/imageomics/bioclip-2), no AI service.

BioCLIP 2 scores an image against ~870k taxa from the TreeOfLife-200M dataset. It runs on this
PC (GPU if there is one), so there's no quota, no key and nothing leaves the machine. The first
run downloads ~4 GB (model + taxon embeddings) to the Hugging Face cache.

What it doesn't do, compared with the LLM backends:
- no written reasoning: `notes` lists the top scores instead of field marks
- no use of the location text or date. Give it a species list instead (--species-list), e.g.
  one made with make_species_list.py for the trip's region; this matters a lot with look-alikes
- it can't tell that there is no animal in the frame: is_wildlife is always true

Scores are softmax probabilities over all taxa, not an LLM's self-reported confidence. When no
single species is likely enough, the answer rolls up to the genus, then the family, adding up
the scores of the species under it.
"""

from __future__ import annotations

import csv
import logging
import os
import threading
from collections import defaultdict
from pathlib import Path

from PIL import Image

MODEL_NAME = "bioclip-2"
# A species (or the genus, family above it) is named only when its score reaches this.
ROLLUP_MIN = 0.5
# Weight of the focus-point crop against the whole frame when combining their scores. The crop
# has the field marks; the frame helps with shape and posture, and with subjects bigger than the crop.
CROP_WEIGHT = 0.6
MAX_ALTERNATIVES = 4
MIN_ALTERNATIVE = 0.01
# Lowercase words that stay lowercase in a common name ("Lord Howe Island Rail" is still fine).
SMALL_WORDS = {"of", "and", "the", "de", "du", "la", "von"}


def tidy_common_name(name: str) -> str:
    """'Crimson-collared tanager' -> 'Crimson-collared Tanager', the IOC style the LLMs use.
    Only first letters are raised, so hyphenated parts and names already right are left alone."""
    words = name.strip().split(" ")
    return " ".join(w if (i and w in SMALL_WORDS) or not w else w[0].upper() + w[1:]
                    for i, w in enumerate(words))


def sci_key(name: str) -> str:
    """Lookup key for a scientific name: genus and species only, lowercased, so a subspecies or
    a difference in case still matches. 'Melanerpes hoffmannii hoffmannii' -> 'melanerpes hoffmannii'."""
    return " ".join(name.split()[:2]).lower()


def common_key(name: str) -> str:
    """Common name with case, spelling and punctuation differences removed, for matching."""
    name = name.lower().replace("grey", "gray")
    return "".join(ch for ch in name if ch.isalpha())


def read_species_list(path: Path) -> list[tuple[str, str, str, str]]:
    """(scientific name, common name, look-alike group, BioCLIP's name) from a text file (one
    scientific name per line) or a CSV with a scientific_name (or species) column and optionally
    common_name, lookalike and bioclip_name columns. Species with the same lookalike value are
    ones BioCLIP mixes up. bioclip_name is the scientific name BioCLIP knows a species by when
    neither name matches (a renamed genus whose common name changed too)."""
    text = path.read_text(encoding="utf-8-sig")
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    if lines and ("," in lines[0] or path.suffix.lower() == ".csv"):
        rows = list(csv.reader(lines))
        header = [h.strip().lower() for h in rows[0]]
        sci = next((header.index(c) for c in ("scientific_name", "species", "name") if c in header), None)
        com = header.index("common_name") if "common_name" in header else None
        look = header.index("lookalike") if "lookalike" in header else None
        alias = header.index("bioclip_name") if "bioclip_name" in header else None

        def col(r, i):
            """Cell i of row r, or '' when the column is missing or the row is short."""
            return r[i] if i is not None and i < len(r) else ""
        if sci is None:   # no header: the first column is the name
            entries = [(r[0], "", "", "") for r in rows if r]
        else:
            entries = [(r[sci], col(r, com), col(r, look), col(r, alias)) for r in rows[1:] if r]
    else:
        entries = [(ln.strip(), "", "", "") for ln in lines]
    return [(" ".join(s.split()[:2]), c.strip(), g.strip().lower(), " ".join(a.split()[:2]))
            for s, c, g, a in entries if len(s.split()) >= 2]


class BioclipIdentifier:
    """Loads BioCLIP 2 once; identify() is safe to call from several threads (calls take turns
    on the GPU, which is fast enough that the other workers barely wait)."""

    def __init__(self, species_list: Path | None = None, device: str | None = None, log=print):
        """Load the model and its taxon embeddings (downloading them on the first run), limit
        them to `species_list` when one is given, and index the taxa by genus and family for
        rolling scores up. `device` is 'cuda' or 'cpu' (default: the GPU if there is one);
        `log` receives the progress lines."""
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
        # Harmless at import: "triton not found" (a GPU compiler this doesn't use).
        logging.getLogger("torch.utils.flop_counter").setLevel(logging.ERROR)
        import torch
        from bioclip import TreeOfLifeClassifier
        from huggingface_hub.utils import logging as hf_logging
        hf_logging.set_verbosity_error()   # "unauthenticated requests": no token needed for public files

        self.torch = torch
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        log(f"Loading BioCLIP 2 on {self.device} (the first run downloads ~4 GB)...")
        self.clf = TreeOfLifeClassifier(device=self.device)
        self.lock = threading.Lock()
        self.filter_note = ""
        # names[i] = [[kingdom, phylum, class, order, family, genus, epithet], common name]: what
        # each answer is called. label_of maps each BioCLIP taxon to its entry in names; None
        # means one to one. With a species list, two BioCLIP taxa (an old and a new name) can
        # both match one list entry, and their scores are added together.
        self.label_of = None
        # Look-alike group of each names index that has one, from the species list's lookalike column.
        self.group_of: dict[int, str] = {}
        if species_list:
            self.names = self._apply_species_list(species_list, log)
        else:
            self.names = self.clf.get_current_txt_names()
        self.txt = self.clf.get_txt_embeddings()
        # Indices under each genus (5) and family (4), for rolling scores up. Keyed by the whole
        # lineage, as a genus name can be used in more than one kingdom.
        self.groups: dict[int, dict[tuple, list[int]]] = {5: defaultdict(list), 4: defaultdict(list)}
        for i, (sci, _) in enumerate(self.names):
            self.groups[5][tuple(sci[:6])].append(i)
            self.groups[4][tuple(sci[:5])].append(i)
        log(f"BioCLIP 2 ready: {len(self.names):,} taxa{self.filter_note}")

    def _apply_species_list(self, path: Path, log) -> list:
        """Keep only the taxa on the list. A name is matched on its scientific name (or its
        bioclip_name), else on its common name: lists from iNaturalist use newer taxonomy than TreeOfLife-200M, so renamed
        genera (Cattle Egret: Bubulcus ibis -> Ardea ibis) only match that way. Matched taxa are
        then reported under the list's names, so tags use the list's current taxonomy.
        Returns the new self.names; also sets label_of, group_of and filter_note."""
        wanted = read_species_list(path)
        if not wanted:
            raise ValueError(f"No scientific names found in {path}")
        by_sci = {sci_key(s): (s, c) for s, c, _, _ in wanted}
        by_sci.update({sci_key(a): (s, c) for s, c, _, a in wanted if a})
        by_common = {common_key(c): (s, c) for s, c, _, _ in wanted if c}
        group_by_sci = {sci_key(s): g for s, _, g, _ in wanted if g}
        keep, label_of, names, index = [], [], [], {}
        for sci, common in self.clf.txt_names:
            hit = by_sci.get(f"{sci[-2]} {sci[-1]}".lower())
            if hit is None and common:
                hit = by_common.get(common_key(common))
            keep.append(hit is not None)
            if hit is None:
                continue
            key = sci_key(hit[0])
            if key not in index:
                index[key] = len(names)
                # BioCLIP's family and above, the list's genus, epithet and common name
                genus, epithet = hit[0].split()[:2]
                names.append([list(sci[:5]) + [genus, epithet], hit[1] or common])
                if key in group_by_sci:
                    self.group_of[index[key]] = group_by_sci[key]
            label_of.append(index[key])
        matched = set(index)
        if not matched:
            raise ValueError(f"None of the {len(wanted)} names in {path} are BioCLIP taxa")
        missing = [s for s, _, _, _ in wanted if sci_key(s) not in matched]
        if missing:
            # Splits and renames whose common name also changed. These can't be predicted.
            shown = ", ".join(missing[:8]) + (", ..." if len(missing) > 8 else "")
            log(f"   species list: {len(missing)} of {len(wanted)} names aren't BioCLIP taxa "
                f"and are left out: {shown}")
        self.clf.apply_filter(keep)
        self.label_of = self.torch.tensor(label_of)
        self.filter_note = f", limited to {len(matched)} species from {path.name}"
        return names

    def _probs(self, images: list[Image.Image]):
        """One row of scores per image, indexed like self.names."""
        torch = self.torch
        with self.lock, torch.no_grad():
            feats = self.clf.create_image_features([img.convert("RGB") for img in images])
            probs = self.clf.create_probabilities(feats, self.txt).detach().cpu()
        if self.label_of is None:
            return probs
        return torch.zeros(probs.shape[0], len(self.names)).index_add_(1, self.label_of, probs)

    def identify(self, crop: Image.Image, frame: Image.Image,
                 k: int = 5) -> tuple[dict, str, list[dict], list[str]]:
        """(result in species_tagger's RESULT_SCHEMA, model label for the record, the top `k`
        species as {common_name, scientific_name, score}, e.g. to hint an AI fallback, and the
        common names of the answer's look-alike group, empty when it has none)."""
        p_crop, p_frame = self._probs([crop, frame])
        probs = CROP_WEIGHT * p_crop + (1 - CROP_WEIGHT) * p_frame
        top = probs.topk(min(k, probs.shape[0]))
        candidates = [dict(self._names_of(int(i)), score=round(float(p), 3))
                      for p, i in zip(top.values, top.indices) if float(p) >= MIN_ALTERNATIVE]
        result = self._result(probs)
        lookalikes = []
        if result["rank"] == "species":
            group = self.group_of.get(int(probs.argmax()))
            if group:
                lookalikes = [self._names_of(i)["common_name"]
                              for i, g in sorted(self.group_of.items()) if g == group]
        return (result, MODEL_NAME + (" (species list)" if self.filter_note else ""),
                candidates, lookalikes)

    def _names_of(self, i: int) -> dict:
        """{common_name, scientific_name} for entry i of self.names. The common name is tidied
        to title case, or is the scientific name when BioCLIP has no common name for it."""
        sci, common = self.names[i]
        sci_name = f"{sci[-2]} {sci[-1]}"
        return {"common_name": tidy_common_name(common) if common else sci_name,
                "scientific_name": sci_name}

    def _result(self, probs) -> dict:
        """Turn one row of combined scores into a result in species_tagger's RESULT_SCHEMA: the
        best species when it reaches ROLLUP_MIN, else its genus or family (see _rollup), with
        the next best species as alternatives and the top three scores in the notes."""
        top = probs.topk(min(50, probs.shape[0]))
        ranked = [(float(p), int(i)) for p, i in zip(top.values, top.indices)]
        species_entry = self._names_of
        best_p, best_i = ranked[0]
        best = self.names[best_i]
        group_note = ""
        if best_p >= ROLLUP_MIN:
            rank, conf, named = "species", best_p, species_entry(best_i)
        else:
            rank, total, named = self._rollup(probs, best)
            # The genus or family total can be high (0.95 for "Picidae") while no species is,
            # and a high confidence would read as a confident ID: band High, no _check flag,
            # reused across a burst. So the confidence is the best species' score, always
            # below ROLLUP_MIN; the group's total goes in the notes.
            conf = best_p
            if rank != "unknown":
                group_note = (f" No species reached {ROLLUP_MIN:.1f}; {named['scientific_name']} "
                              f"({rank}) totals {total:.2f}.")
        alternatives = [species_entry(e) for p, e in ranked[1 if rank == "species" else 0:]
                        if p >= MIN_ALTERNATIVE][:MAX_ALTERNATIVES]
        scores = ", ".join(f"{species_entry(e)['common_name']} {p:.2f}" for k, (p, e) in enumerate(ranked[:3])
                           if k == 0 or p >= MIN_ALTERNATIVE)
        # BioCLIP's lineage of the best species, for the everyday group (species_groups.py). For
        # snakes and lizards it's shifted one place (class "Squamata", no order); the group
        # lookup goes by family first, so that doesn't matter.
        lineage = best[0] if rank != "unknown" else ["", "", "", "", ""]
        return {
            "is_wildlife": True,
            "common_name": named["common_name"],
            "scientific_name": named["scientific_name"],
            "rank": rank,
            "class": lineage[2] or "",
            "order": lineage[3] or "",
            "family": lineage[4] or "",
            "confidence": round(conf, 3),
            "notes": f"BioCLIP 2 scores (no field-mark reasoning): {scores}{self.filter_note}.{group_note}",
            "alternatives": alternatives,
        }

    def _rollup(self, probs, best):
        """(rank, summed score, names) for the best species' genus, else its family, when that
        reaches ROLLUP_MIN; 'unknown' with the best species' score and no names otherwise."""
        sci = best[0]
        for level, idx in (("genus", 5), ("family", 4)):
            if not (sci[idx] or "").strip():
                # Some taxa (mostly fossils) have no family recorded; a blank isn't a group.
                continue
            total = float(probs[self.groups[idx][tuple(sci[:idx + 1])]].sum())
            if total >= ROLLUP_MIN:
                label = f"{sci[idx]} sp." if level == "genus" else f"{sci[idx]} (family)"
                return level, total, {"common_name": label, "scientific_name": sci[idx]}
        return "unknown", float(probs.max()), {"common_name": "", "scientific_name": ""}
