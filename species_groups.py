"""Everyday group names (Owls, Warblers, Tits, Waders...) for a result, from its taxonomy.

Groups follow how birders and naturalists in Britain talk, not strict taxonomy: Barn Owl
(Tytonidae) and Long-eared Owl (Strigidae) are both Owls; Blue Tit, Long-tailed Tit and Bearded
Tit are all Tits though they're three families. Looked up by genus (for the few families that
mix everyday groups, like gulls and terns), then family, then order, then class, so something
off the tables still gets "Other birds", "Other insects" and so on.

Names are matched case-insensitively. Families are as BioCLIP and the AIs (IOC for birds) give
them; a few older names are listed too, as an AI may use them.
"""

from __future__ import annotations

# Genera whose family is mostly another group.
GENUS_GROUPS = {
    # Laridae: gulls, but also terns, noddies and skimmers.
    **dict.fromkeys(["sterna", "sternula", "thalasseus", "chlidonias", "gelochelidon",
                     "hydroprogne", "onychoprion", "anous", "gygis", "rynchops"], "Terns"),
    # Muscicapidae: chats, but also the Old World flycatchers.
    **dict.fromkeys(["muscicapa", "ficedula", "cyornis", "eumyias", "niltava",
                     "bradornis", "melaenornis"], "Flycatchers"),
    # Cardinalidae: grosbeaks, but Piranga (Summer, Scarlet Tanager) are tanagers to anyone watching them.
    "piranga": "Tanagers",
}

FAMILY_GROUPS = {
    # ---- birds
    **dict.fromkeys(["strigidae", "tytonidae"], "Owls"),
    **dict.fromkeys(["phylloscopidae", "sylviidae", "acrocephalidae", "locustellidae", "cettiidae",
                     "cisticolidae", "scotocercidae", "parulidae"], "Warblers"),
    **dict.fromkeys(["fringillidae", "estrildidae"], "Finches"),
    **dict.fromkeys(["paridae", "aegithalidae", "remizidae", "panuridae"], "Tits"),
    **dict.fromkeys(["emberizidae", "calcariidae"], "Buntings"),
    **dict.fromkeys(["passeridae", "passerellidae"], "Sparrows"),
    "muscicapidae": "Chats",   # Robin, Stonechat, Wheatear, Redstart, Nightingale
    "turdidae": "Thrushes",
    "corvidae": "Crows",
    "motacillidae": "Wagtails & pipits",
    "alaudidae": "Larks",
    "hirundinidae": "Swallows & martins",
    "laniidae": "Shrikes",
    "sturnidae": "Starlings",
    "troglodytidae": "Wrens",
    "certhiidae": "Treecreepers",
    "sittidae": "Nuthatches",
    "prunellidae": "Accentors",
    "regulidae": "Crests",
    "cinclidae": "Dippers",
    **dict.fromkeys(["bombycillidae", "ptilogonatidae"], "Waxwings"),
    **dict.fromkeys(["icteridae", "oriolidae"], "Orioles"),
    "vireonidae": "Vireos",
    **dict.fromkeys(["thraupidae", "mitrospingidae", "rhodinocichlidae"], "Tanagers"),
    "cardinalidae": "Cardinals & grosbeaks",
    **dict.fromkeys(["tyrannidae", "tityridae"], "Flycatchers"),
    "cotingidae": "Cotingas",
    "pipridae": "Manakins",
    "furnariidae": "Ovenbirds & woodcreepers",
    **dict.fromkeys(["thamnophilidae", "formicariidae", "grallariidae", "conopophagidae"], "Antbirds"),
    "rhinocryptidae": "Tapaculos",
    "polioptilidae": "Gnatcatchers",
    "mimidae": "Mockingbirds",
    **dict.fromkeys(["accipitridae", "pandionidae", "falconidae", "cathartidae", "sagittariidae"],
                    "Birds of prey"),
    "anatidae": "Wildfowl",
    **dict.fromkeys(["scolopacidae", "charadriidae", "haematopodidae", "recurvirostridae",
                     "burhinidae", "glareolidae", "jacanidae"], "Waders"),
    "laridae": "Gulls",
    "stercorariidae": "Skuas",
    "alcidae": "Auks",
    **dict.fromkeys(["procellariidae", "hydrobatidae", "oceanitidae", "diomedeidae", "sulidae",
                     "fregatidae", "phaethontidae"], "Seabirds"),
    **dict.fromkeys(["phalacrocoracidae", "anhingidae"], "Cormorants"),
    "pelecanidae": "Pelicans",
    "ardeidae": "Herons & egrets",
    "threskiornithidae": "Ibises & spoonbills",
    "ciconiidae": "Storks",
    "phoenicopteridae": "Flamingos",
    "gaviidae": "Divers",
    "podicipedidae": "Grebes",
    **dict.fromkeys(["rallidae", "aramidae", "heliornithidae"], "Rails"),
    "gruidae": "Cranes",
    "otididae": "Bustards",
    **dict.fromkeys(["phasianidae", "odontophoridae", "numididae", "cracidae"], "Gamebirds"),
    "columbidae": "Pigeons & doves",
    "cuculidae": "Cuckoos",
    **dict.fromkeys(["caprimulgidae", "nyctibiidae", "steatornithidae"], "Nightjars"),
    "apodidae": "Swifts",
    "trochilidae": "Hummingbirds",
    "alcedinidae": "Kingfishers",
    "momotidae": "Motmots",
    "coraciidae": "Rollers",
    "meropidae": "Bee-eaters",
    "upupidae": "Hoopoes",
    "picidae": "Woodpeckers",
    "ramphastidae": "Toucans",
    **dict.fromkeys(["capitonidae", "semnornithidae"], "Barbets"),
    "bucconidae": "Puffbirds",
    "galbulidae": "Jacamars",
    "trogonidae": "Trogons",
    **dict.fromkeys(["psittacidae", "psittaculidae", "cacatuidae"], "Parrots"),
    "tinamidae": "Tinamous",
    # ---- mammals
    "cervidae": "Deer",
    **dict.fromkeys(["bovidae", "suidae", "equidae", "tayassuidae", "tapiridae"], "Hoofed mammals"),
    "canidae": "Foxes & dogs",
    "felidae": "Cats",
    "mustelidae": "Weasels, badgers & otters",
    "procyonidae": "Raccoons & coatis",
    **dict.fromkeys(["phocidae", "otariidae", "odobenidae"], "Seals"),
    "sciuridae": "Squirrels",
    **dict.fromkeys(["muridae", "cricetidae"], "Mice, rats & voles"),
    "gliridae": "Dormice",
    "castoridae": "Beavers",
    "erinaceidae": "Hedgehogs",
    "soricidae": "Shrews",
    "talpidae": "Moles",
    "macropodidae": "Kangaroos & wallabies",
    "didelphidae": "Opossums",
    # ---- reptiles (BioCLIP's reptile lineages have no order, so these go by family)
    **dict.fromkeys(["colubridae", "natricidae", "viperidae", "elapidae", "boidae", "pythonidae"],
                    "Snakes"),
    **dict.fromkeys(["lacertidae", "anguidae", "iguanidae", "dactyloidae", "corytophanidae",
                     "phrynosomatidae", "gekkonidae", "sphaerodactylidae", "scincidae", "teiidae",
                     "agamidae", "chamaeleonidae", "varanidae"], "Lizards"),
    **dict.fromkeys(["emydidae", "testudinidae", "cheloniidae", "dermochelyidae", "geoemydidae",
                     "kinosternidae", "trionychidae"], "Turtles & tortoises"),
    **dict.fromkeys(["crocodylidae", "alligatoridae"], "Crocodiles"),
    # ---- insects
    **dict.fromkeys(["hesperiidae", "lycaenidae", "nymphalidae", "papilionidae", "pieridae",
                     "riodinidae"], "Butterflies"),
    **dict.fromkeys(["apidae", "megachilidae", "andrenidae", "halictidae", "colletidae",
                     "melittidae"], "Bees"),
    "vespidae": "Wasps",
    "formicidae": "Ants",
    "syrphidae": "Hoverflies",
}

ORDER_GROUPS = {
    "strigiformes": "Owls",
    "accipitriformes": "Birds of prey",
    "falconiformes": "Birds of prey",
    "anseriformes": "Wildfowl",
    "galliformes": "Gamebirds",
    "procellariiformes": "Seabirds",
    "cetacea": "Whales & dolphins",
    "chiroptera": "Bats",
    "lagomorpha": "Rabbits & hares",
    "primates": "Monkeys",
    "pilosa": "Sloths & anteaters",
    "cingulata": "Armadillos",
    "anura": "Frogs & toads",
    "caudata": "Newts & salamanders",
    "testudines": "Turtles & tortoises",
    "crocodylia": "Crocodiles",
    "lepidoptera": "Moths",   # the butterfly families are picked out above
    "odonata": "Dragonflies & damselflies",
    "hymenoptera": "Bees, wasps & ants",
    "coleoptera": "Beetles",
    "diptera": "Flies",
    "hemiptera": "Bugs",
    "orthoptera": "Grasshoppers & crickets",
    "mantodea": "Mantises",
    "araneae": "Spiders",
}

CLASS_GROUPS = {
    "aves": "Other birds",
    "mammalia": "Other mammals",
    "amphibia": "Amphibians",
    "reptilia": "Reptiles",
    "squamata": "Reptiles",   # BioCLIP puts the order where the class goes for snakes and lizards
    "testudines": "Turtles & tortoises",
    "insecta": "Other insects",
    "arachnida": "Spiders & relatives",
    "actinopterygii": "Fish",
    "gastropoda": "Snails & slugs",
    **dict.fromkeys(["magnoliopsida", "liliopsida", "pinopsida", "polypodiopsida"], "Plants"),
    **dict.fromkeys(["agaricomycetes", "lecanoromycetes"], "Fungi & lichens"),
}


def _key(name) -> str:
    return (name or "").strip().lower()


def group_for(result: dict) -> str | None:
    """The everyday group for a result with class, order and family (scientific names), or None
    when it isn't wildlife or nothing about it is known."""
    if not result.get("is_wildlife"):
        return None
    genus = ""
    if result.get("rank") in ("species", "subspecies", "genus"):
        genus = _key((result.get("scientific_name") or "").split(" ")[0])
    return (GENUS_GROUPS.get(genus)
            or FAMILY_GROUPS.get(_key(result.get("family")))
            or ORDER_GROUPS.get(_key(result.get("order")))
            or CLASS_GROUPS.get(_key(result.get("class"))))
