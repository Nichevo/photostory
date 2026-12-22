# PhotoStory

Makes a short PDF of the trips you took together, from your own photos: a cover page with an overview
map and a list of trips, then one page per trip with a map of the places you visited, the dates, how many
nights, and a few photos of the two of you.

Everything runs on your computer. Your photos are not uploaded anywhere. The only things fetched from
the internet are map tiles and place names (OpenStreetMap), and the face models the first time.

## What it looks like

These screenshots use made-up demo photos and names. In the real app the maps are OpenStreetMap street maps.

| The cover page | Where you went | A page per trip |
| --- | --- | --- |
| <img src="docs/screenshots/pdf-cover.png" width="260" alt="The cover page with a photo, an overview map, the trips and highlights"> | <img src="docs/screenshots/pdf-maps.png" width="260" alt="A page of small maps, one per trip"> | <img src="docs/screenshots/pdf-trip.png" width="260" alt="A trip page with a map, a highlight, a short story and captioned photos"> |

**Choose your photos and dates**

<img src="docs/screenshots/app-setup.png" width="800" alt="The setup screen: photo folder, reference photos, dates and home town">

**Tick the trips you want from the ones it found**

<img src="docs/screenshots/app-pick.png" width="800" alt="The list of trips found, with tick boxes, dates, nights and places">

**Check each trip, swap photos and mark highlights** (green tags mark photos where both of you were recognised)

<img src="docs/screenshots/app-review.png" width="800" alt="Reviewing a trip: the chosen photos and other photos to pick from">

## Start it

1. Install Python 3 from <https://www.python.org/downloads/> if you don't have it
   (on Windows, tick "Add Python to PATH" in the installer).
2. Double-click **start-mac.command** (Mac) or **start-windows.bat** (Windows).
   The first run takes a minute or two to install what it needs. On a Mac, if it says the file can't be
   opened, right-click it, choose Open, then Open again.
3. Your browser opens the PhotoStory page.

### Or with Conda

If you use Anaconda or Miniconda, you can keep everything in its own Conda environment instead.
Open the **Anaconda Prompt**, go to the PhotoStory folder, and run this once:

```
conda env create -f environment.yml
```

Then, to start PhotoStory, double-click **start-conda.bat**, or run this in the Anaconda Prompt:

```
conda activate photostory
python -m photostory
```

After updating PhotoStory, run `conda env update -f environment.yml` once.

To remove it all later, run `conda env remove -n photostory` and delete the folder.

## Use it

PhotoStory keeps each document as a **story**. Pick one from the Story list at the top, or click
**New story**. Everything in a story is saved as you go (trips, ticks, photos, captions, highlights,
map areas), so you can close the app and carry on later.

1. **Photo folder**: your Dropbox photos, e.g. `Dropbox/Camera Uploads`. Subfolders are included.
   If Dropbox keeps files "online-only", PhotoStory will make Dropbox download every photo it reads,
   so pick a folder that's available offline, or expect the first scan to take a while.
2. **Reference photos** (optional but recommended): make a folder like this
   ```
   people/
     Alex/    5 to 10 photos with only Alex's face in them
     Sam/     5 to 10 photos with only Sam's face in them
   ```
   Use clear photos from different years and angles. The subfolder names are used as your names.
   With these, PhotoStory picks photos where both of you are recognised. Without them, it picks sharp
   photos spread across each trip and you choose.
   **Google Maps Timeline** (optional): a backup for photos with no location of their own. Each photo
   gets the place Timeline says you were at the moment it was taken. See
   [Exporting your Google Timeline](#exporting-your-google-timeline).
3. **From / To**: the date range to cover. Leave both blank to look through every photo.
4. **Home**: your town, e.g. `Bristol, UK`. Anything more than 50 km from home counts as a trip.
   Add a line for each place if you've lived in more than one.
5. Click **Find trips**. The first scan of a big folder can take a while; later scans are fast.
   You get a list of the trips it found, with dates, nights and places. If a trip is missing, open
   **Photos by month** to see whether those photos have locations.
   Next time you open the story the settings are folded away; click **Refresh trips** only when you've
   added photos or changed a setting. Your choices are kept.
6. A trip that covers more than one area (e.g. Shanghai then Beijing) can be split with
   **Split into N**, one trip per area, or joined back later.
7. Tick the trips you want, then click **Choose photos for the ticked trips**. Photos are only
   analysed for the trips you tick, so this stays quick even if you scanned years of photos.
8. If PhotoStory isn't sure about some faces, it asks **Is this Alex?** Answer and it remembers,
   for this and every later story. If it's someone else who matters, such as one of your children or
   a parent, click **Someone else important…** and give their name: from then on they're recognised
   too, and photos of you both with them (e.g. a family dinner) are preferred. You can also add more
   reference photos and click **Check faces again**.
9. Check each trip: rename it, click photos to add or remove them, give photos captions, and click
   **Make highlight** for special moments such as getting engaged or dinner with family.
   **Write captions and story** drafts a caption for each photo and a short story of the places you
   visited each day, from where the photos were taken. It names famous landmarks nearby (e.g. the
   Great Wall or Sky Tower, from OpenStreetMap) and spots photos taken on a plane, train or boat
   (from the photo's GPS speed and height, open water or railway lines on the map, and your Google
   Timeline if you added it). It's all editable.
10. Open **Map: places, area shown and close-ups** under a trip to:
   * untick places that are wrong (e.g. a bad GPS fix), so they're left off the maps;
   * zoom or move the trip's map (it shows the whole trip unless you change it);
   * choose **close-up maps**: PhotoStory spots small areas where you took lots of photos, which are
     often special places, and gives each ticked one a zoomed-in map on a page after the trip.
   Open **Cover page** to choose the cover photo and the first page's map area. With one trip, the first
   page shows that whole trip's map.
11. Click **Make PDF**. PDFs are saved in the story's folder under `PhotoStory/stories` in your home folder.

## How trips are worked out

* Each photo's date, time and GPS position come from the photo file itself (EXIF), the data your phone
  records when you take it. If there's no date inside the file, one in its name (e.g. `IMG_20240512_143321.jpg`)
  is used. Photos without a date, and screenshots, are skipped.
* A trip is a run of photos taken away from home, with no gap of more than 36 hours. Trips shorter than
  one night are skipped unless you change "Shortest trip" to 0.
* Within a trip, photos within 30 km of each other are one stop. The nights at each stop are guessed from
  where the last photo of each day was taken; a day without photos counts as spent where you were before it.
* Photos without GPS, taken during a trip, are included in that trip.
* In the PDF, photos are cropped a little to line up neatly, keeping everyone's face in view.
* Photos without GPS still show a trip abroad if they were taken in another time zone than home's
  (phones record the time zone; daylight saving at home is allowed for). Type where it was under the trip,
  e.g. `Shanghai, China`.
* A trip it can't find at all (no GPS and the same time zone as home) can be added by its dates
  with **Add a trip it didn't find**. If the dates cover a trip it did find, the new one takes its place; remove
  the new one to go back.
* The PDF says dates and places come from the photo files, and marks any that came from your Google Timeline,
  a file name or you.
* If your photos have no location, turn it on in the camera: on Samsung, Camera › Settings ›
  Location tags; on iPhone, Settings › Privacy › Location Services › Camera.

## Exporting your Google Timeline

Timeline is now kept on your phone, so export it from the phone that had Timeline turned on:

* **Android:** Settings › Location › Location services › Timeline › **Export Timeline data**. This saves
  `Timeline.json`; put it somewhere your PC can see (e.g. Dropbox).
* **iPhone:** Google Maps › your profile picture › Your Timeline › ⋯ › Location & privacy settings ›
  **Export Timeline data**.
* **Older history** (before it moved to the phone) may be in Google Takeout: takeout.google.com ›
  Location History (Timeline). Point PhotoStory at `Records.json` or the `Semantic Location History` folder.

Add one line per file or folder if you have several (e.g. both phones). Timeline data stays on your
computer; PhotoStory only reads it.

## Command line (optional)

```
python -m photostory scan --photos "~/Dropbox/Camera Uploads" --people ~/PhotoStory/people \
    --from 2023-01-01 --to 2025-12-31 --home "Bristol, UK"
python -m photostory pdf
```

## Tests

```
pip install pypdf
python -m unittest
```

They use made-up photos and don't need the internet.
