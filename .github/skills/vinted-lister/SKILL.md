---
name: vinted-lister
description: >-
  Turn phone photos of clothes into honest, good-looking Vinted listings. Use
  when the user shares or drops photos of garments (chat or inbox/) and asks to
  "sell", "list", "lägg upp", "sälj", "gör annonser", "skapa utkast",
  "publicera", or similar. Groups photos per garment, reads brand/size/label,
  judges condition and defects, makes product photos that show the garment
  exactly as it is (studio backdrops, or AI flat-lays in an environment the
  owner picks), fetches Vinted's recommended price, shows everything in a local
  review page (studio) and creates drafts or publishes on Vinted.
---

# Vinted Lister

The owner wants selling clothes to be effortless: they share photos, you do the
rest. Default to **drafts**; publish only when the owner says so ("publicera
direkt", "lägg ut dem", "kör live").

## Honesty rules (non-negotiable)

Buyers must get exactly what the photos show.

1. **Never repaint or "fix" the garment.** There are two kinds of product photo:
   - *Studio photos* (`vinted photos`, step 5) only swap the background: the
     garment is cut out and pasted back from the original pixels, with global
     light/colour only. AI makes just the empty backdrop plates in
     `assets/backdrops/`.
   - *AI product photos* (step 5b, when the owner wants them) redraw the
     owner's own photo of that exact garment as a flat-lay (front, back, label)
     in the environment the owner picked. They are only allowed when faithful:
     same colour, cut, panels, pockets, zips, logos, label text and size, and
     the same wear and flaws. Nothing is added, removed or made to look newer.
     Check every image against the photo before importing it; regenerate or
     drop anything that differs. Never make AI versions of flaw close-ups.

   By default, listings with any AI image are flagged `ai_photo` on Vinted.
   Vinted recommends the flag but doesn't require it, so the owner can turn it
   off in the studio's Inställningar (`ai_flag`); respect that. The files
   always carry the IPTC AI tag.
2. **Every visible flaw is disclosed**: list it in `defects`, say it plainly in
   the description, and add a close-up via `details` (box around the flaw).
   Look specifically for: pilling (noppor), stains (fläckar), marks, discolouring
   or fading, holes, loose threads, worn cuffs/collars, broken zips/buttons,
   peeling print, anything the owner mentions.
3. **Condition**: used unless the owner says new. `very_good` (Mycket bra) for
   used with no visible flaws; `good` (Bra) for visible minor wear such as
   pilling or a small mark; `satisfactory` (Tillfredsställande) for clear flaws.
   `new_without_tags` / `new_with_tags` only if the owner says so (or shop tags
   are visible on the garment).
4. **Don't invent facts.** Material only from the care label; measurements only
   if the owner gives them; never claim "rökfritt hem", "djurfritt" etc. - that
   belongs in the owner's footer setting in the studio.
5. One **unedited** photo of the whole garment is in every listing by default.
   The owner chooses the photos freely in the studio and may take it out;
   don't take it out for them. By default the description gets a one-line
   note on how the photos were made (backgrounds swapped, or AI-made from the
   owner's photos of this garment, plus that an unedited photo is included
   while it is); the owner can turn it off (`photo_note`). Decor in AI photos
   is always noted as not included.
6. Check every cut-out on the product's `qa/sheet.jpg` before showing it to the
   owner (step 5). If a cut-out lost part of the garment, use the original.

## Setup (once per machine)

```bash
python -m venv .venv            # or: uv venv --python 3.12 .venv
.venv/bin/pip install -e .      # Windows: .venv\Scripts\pip install -e .
vinted login                    # opens a browser window once; session -> .env
```

The first `vinted photos` run downloads the cut-out model (~1 GB, BiRefNet).

## Step by step

### 1. Collect the photos
- Photos shared in chat: pass their paths to `vinted intake <file|folder> ...`
  (copies them into `inbox/` under their original names, skips duplicates).
  Without paths it picks up new images from VS Code's chat-image folder and
  phone uploads in `.pocket-pilot/uploads/`.
- Photos dropped straight into `inbox/` need no step (HEIC/JPG/PNG all fine).
- When the owner says how many photos each garment has ("tre bilder per jacka,
  fyra på den sista"), group by that order and check it against the sheet.

### 2. Group photos per garment
`vinted sheet` writes numbered contact sheets to `.preview/inbox-N.jpg`
(~1250 px wide). View each sheet **once**; never view full-size originals unless
you must read a small label - then crop just that area. Typical set: front,
back, label/size tag, close-ups. Retakes may come much later in numbering.
Genuine orphans (can't tell which garment) go to `review/` with an `OBS.txt`.

### 3. Identify each garment
From the photos decide: brand (label), type, section (Herr/Dam/Barn - from cut,
label or ask once for the whole batch), size (label; letter or EU), colour(s),
material (care label only), condition (rules above), every visible flaw with a
box `[x0, y0, x1, y1]` as fractions of that photo for a close-up, the role of
each photo (`front`, `back`, `side`, `label`, `detail`, `other`) and its pose
(`flat` if laid flat, `hanging` if on a hanger/hook - framed with the hanger at
the top, wall backdrop available), and the package size: `small` (t-shirts,
shirts, thin tops), `medium` (knits, light/hybrid jackets, softshells) or
`large` (coats, winter and long puffer jackets). The buyer pays the shipping.

Category: `vinted catalogs <keyword>` (works offline from the bundled cache);
pick the exact path, e.g. `2536 Herr > Kläder > Kappor & jackor > Jackor > Dunjackor`
or `1908 Dam > Kläder > Kappor & jackor > Jackor`. Sizes per category:
`vinted sizes --catalog <id>`; everything a category asks for:
`vinted attributes <id>`.

### 4. Create the product
Write the JSON to a file (robust on every shell) and create the product:

```bash
vinted new --slug rab-dunjacka-m --photo IMG_0101.HEIC --photo IMG_0102.HEIC --photo IMG_0103.HEIC \
  --roles front,back,label --poses flat,flat,flat --file .preview/rab.json
```

`--photo` takes a path, an inbox file name or a number `N` (the photo's number
in `vinted intake`; don't write `#N` - PowerShell treats `#` as a comment).
The photos move from `inbox/` to `products/NN-slug/source/`; upright copies
without camera metadata go to `originals/NN-<source-name>.jpg` (see
`vinted show <id>`). JSON shape:

```json
{
  "listing": {
    "title": "Rab dunjacka marinblå strl M",
    "description": "Varm dunjacka från Rab ...\n\nSkick: Bra – noppor på vänster ärmmudd (se närbild).",
    "brand": "Rab", "catalog_id": 2536, "size": "M", "condition": "good",
    "colors": ["Marinblå"], "materials": ["Dun", "Polyester"], "package_size": "large",
    "measurements": {"width_cm": 58, "length_cm": 70}
  },
  "defects": ["Noppor på vänster ärmmudd"],
  "details": [{"photo": "originals/01-img-0101.jpg", "box": [0.04, 0.58, 0.22, 0.73], "label": "Noppor på ärmmudden"}],
  "notes": "Storleken läst från lappen i nacken."
}
```

Change anything later with `vinted set <id> --file x.json` (names such as
brand/size/colours are resolved to Vinted ids at upload time).

### 5. Make the photos and check them
`vinted photos all` (≈10–20 s per photo on CPU) writes per photo an unedited
`original.jpg` plus one composite per style, the close-ups, and
`products/<id>/qa/sheet.jpg` (original | mask outline | studio | AI backdrop).
View each sheet once and check: the magenta outline follows the whole garment
(hood, sleeves, straps included; no floor or hanger chunks), flaws are visible
in the composites, close-ups frame the flaw. If a photo's cut-out is wrong, set
that photo's role to `label` (no cut-out) or the product's `style` to
`original`, then rerun `vinted photos <id> --force`.

### 5b. AI product photos in an environment (when the owner wants them)
Phone photos of clothes on a hanger look dull; an AI flat-lay of the same
garment sells better. The scenes are in `vinted/aiphotos.py` (Betong & solljus,
Ekgolv & eukalyptus, Marmor & accessoarer, Linne & torkade blommor, Ljusgrå
studio). To let the owner choose, make the front photo of one garment in every
scene (steps 1-4 below with `--scene`). The studio then shows them side by side
under **Miljö för AI-bilderna**. The owner taps one, which becomes the style
for every garment not yet published, and writes "kör". Then, per garment:

1. Write an `ai_brief` in English, saying what the photos show, with
   `vinted set <id> --file brief.json`:
   ```json
   {"ai_brief": {
     "kind": "jacket", "closed": "zipped up",
     "front": "black quilted nylon front panels, black ribbed-knit sleeves, a small black logo patch on the left chest",
     "back": "black ribbed knit all over, a quilted yoke across the shoulders",
     "label": "black woven label reading 'HOLEBROOK' over 'SWEDEN', size tab 'L' below it",
     "flaws": {"label": "frayed grey stitching on the inner collar"}}}
   ```
   Name colours exactly (navy vs black), every panel, pocket, zip and print, the
   exact label text and size, and per photo the wear that must stay visible.
2. `vinted ai-status` lists what is missing in the chosen scene.
   For each missing photo, run `vinted ai-prompt <id> <front|back|label>`, which
   prints the reference photo and the prompt. Generate the image with exactly
   that prompt and the reference photo attached as the input image. Run several
   at once.
3. Compare each result with the reference in a zoomed side-by-side (≤1280 px).
   Check:
   - label text and size, letter for letter (a misspelled brand looks like a
     fake to buyers)
   - logos, pockets, zips and colour
   - no hanger remnants
   - no invented pattern or texture, judged on a crop at full resolution (1:1).
     On plain fabric the model tends to draw a faint swirly or paisley texture
     that only shows there. Don't judge fine checks on a scaled-down crop:
     shrinking adds moiré that looks like warped checks
   - pattern size: as many checks between two buttons as in the photo
   - colour: pale colours tend to come out too saturated and deep ones too
     light; compare the garment's median colour in the photo and the image
   - every flaw in the brief is still visible

   If anything differs, sharpen the brief and regenerate. If the label can't be
   made exact, skip the AI label; the real label photo is used instead.
4. `vinted ai-import <id> <role> <file>` saves the image as
   `products/<id>/ai/<scene>/<role>.jpg`, with metadata stripped and the AI tag
   added. A draft that uses the scene is marked as changed. For plain fabric
   (oxford, chambray, poplin) add `--plain` to the front and back: it evens
   out the texture the model invented, on the garment only. Seams, stitching,
   buttons, pockets and logos stay, and the floor and decor are untouched.
   Never use it on patterns or label close-ups.

By default the listing has the AI photos first, then the real close-ups of
flaws, then one unedited photo of the whole garment. The owner's front, back
and label photos are available but off by default. Their other photos (e.g. a
close-up of a print) stay in. A garment with no AI photos in the scene uses its
studio photos.

### 6. Price
`vinted price all` uploads the hero photo the way the upload form does and asks
Vinted for its recommended price band (min/mid/max) and similar sold items.
The price follows `VINTED_PRICE_STRATEGY` (default `recommended` = middle of
the band, rounded to 10 kr). Prices the owner set by hand are kept.

Brands missing from Vinted's brand search get no suggestion. Then the band
comes from active listings of that brand in the same category (shown as such in
the studio) and the brand is sent as free text. Many store brands exist on
Vinted as hidden brands: once the first draft is saved, Vinted's brand id is
stored on the product, so `vinted price <id> --force` then gives Vinted's own
recommendation (the draft is marked changed; `vinted upload <id>` updates it).

### 7. Let the owner review
Make sure the studio runs (`vinted studio`, default http://127.0.0.1:8765/,
keep it running in the background) and give the owner the link - always the
`127.0.0.1` URL; the owner's own tunnel makes it reachable from the phone. At
the top they pick the environment for the AI photos (step 5b). Per garment
they see the listing's photos numbered in order (photo 1 is the cover), and
under a divider the photos that are left out. They tap a photo to add or remove
it, and drag photos to change the order (on the phone: hold, then drag). The
magnifier shows a photo large and compares it with the original. On a wide
screen they can drag the line between photos and text sideways. They can pick a
style (AI environment, studio colours or AI backdrops), and edit the title,
price, condition, size, package size and description, then press **Spara som utkast
på Vinted** or **Publicera direkt**. The top bar has **Spara alla N som
utkast** (also updates changed drafts) and **Publicera alla utkast**.
Everything autosaves to `product.json`. If the session is missing,
the owner logs in from the studio itself (the login window on the PC is
streamed to the page, so it works from the phone). If the owner wants to skip
review, go to step 8.

### 8. Drafts / publish
- `vinted upload all` - drafts for every product still in review.
- `vinted upload all --publish` (or `vinted upload <id> --publish`) - publish.
- `vinted publish <id>` / `vinted publish all` - publish existing drafts.
Report the Vinted links. Drafts also appear among the owner's drafts in the
Vinted app, where they can publish them too.

### 9. Listings that are already on Vinted: new photos and edits
When the owner shares links to their own published listings and wants better
photos:

1. `vinted import-live <links or ids>` downloads each listing's photos and
   makes a product with status `live`. The downloads are also kept in
   `source/` as a backup. The card shows the listing's fields as they are on
   Vinted.
2. Set each photo's `role` (front/back/label) and `pose` (`hanging`/`flat`) in
   `products/<id>/product.json`, then run `vinted photos <id>`.
3. Make the AI photos as in step 5b.
4. The owner approves in the studio. Live cards say **Publicerad – nya bilder
   att godkänna**. The owner picks and orders the photos, then presses **Byt
   bilderna i annonsen** (or **Byt bilderna i alla N annonser** at the top).
   If the owner says so, run `vinted update-live <id|all>` instead.

Every listing on Vinted can be edited in the studio afterwards, whether it was
imported or published from the studio: title, price, condition, size, package
size, description and the photos. Edits are saved in the studio only. The card
lists them ("Ändrat här: titel, pris") and offers **Spara ändringarna på
Vinted** or **Ångra ändringarna**. Nothing reaches Vinted before the owner
presses the button. **Hämta från Vinted** reads a listing back after the owner
edited it on Vinted directly (`vinted sync-live <id|all>`).

A published listing can't become a draft without being taken down, so the
studio is where the owner approves. An update is built from the listing as it
is on Vinted now, plus the new photos and the fields edited here. Edits the
owner made directly on Vinted stay. The AI flag stays as it was unless the
owner's setting turns it on, and no note is added to the description.
Afterwards the update reads the listing back and checks it. The photos must be
the same number as chosen, with none of the old ones left; Vinted gives
attached photos new ids. The edited fields must be as sent, and everything else
unchanged.

Vinted refuses any edit of a listing whose size comes from an older size list
("Fyll i storlek för att fortsätta"). Shirts listed with 2436/2437 ("M"/"L")
now need 208/209. The update moves such a size to the one with the same label
in the category. If no size has that label, it stops before uploading anything
and the owner picks a size in the studio. Never send anything to a published
listing before the owner says so.

## Writing the listing (Swedish for vinted.se)

- **Title** (≤ 60 chars works best): brand + type + colour + "strl" size +
  one key feature. "Rab dunjacka marinblå strl M", "Arket ullkappa svart strl 38".
- **Description**: 2–4 short paragraphs - what it is and key features (hood,
  pockets, fit, lining), material from the label, a condition sentence that
  names every flaw and points to the close-ups, measurements if given.
  Friendly and factual; no hype, no emoji walls, no hashtags.

## CLI reference

```
vinted login | whoami                     session
vinted intake [files|folders] [--hours N] chat photos -> inbox/, list inbox
vinted sheet [files]                      numbered contact sheets -> .preview/
vinted new --slug S --photo F ... [--roles ..] [--poses ..] [--file J]
vinted set <id> --file J                  merge JSON into product.json
vinted photos <id|all> [--force]          variants, close-ups, QA sheet
vinted ai-status [--scene S]              AI photos per garment in the chosen environment
vinted ai-prompt <id> <role> [--scene S]  reference photo + prompt for one AI photo
vinted ai-import <id> <role> <file> [--plain] [--scene S]   add a checked AI photo (--plain: plain fabric)
vinted show <id> | list                   inspect products
vinted price <id|all> [--force]           Vinted's recommended price + similar sold
vinted studio [--port 8765]               local review page
vinted upload <id|all> [--publish]        create/update drafts (or publish)
vinted publish <id|all|draft-id>          publish drafts
vinted import-live <links|ids>            published listings -> studio (new photos, edits)
vinted update-live <id|all>               send new photos + studio edits to them (after the owner's OK)
vinted sync-live <id|all>                 read them back after the owner edited them on Vinted
vinted drafts | delete-draft <id>         drafts on the account
vinted catalogs|brands|colors|sizes|attributes|conditions   lookups
vinted draft ...                          one-off draft straight from photos (legacy)
vinted ads | item | edit | reprice        manage live ads
```

## Notes
- Session: `vinted login` once; tokens refresh automatically and are shared
  safely between the CLI and the studio. If Vinted ends the session, it is
  removed from `.env`. The studio then shows **Logga in på Vinted** (the owner
  logs in from the phone); or run `vinted login`.
- **Image budget**: view contact sheets, not originals; ~1250 px wide max; never
  the same image twice.
- **Updating a draft** re-uploads the photos (reusing stale upload ids wipes a
  draft's photos); `vinted upload` handles this.
- **Editing a LIVE ad** uses `PUT /item_upload/items/{id}`; `vinted edit`
  preserves photos.
- Never commit personal data: `inbox/`, `products/`, `posted/`, `review/`,
  `.env`, `LISTINGS.md` and `.preview/` are gitignored.
