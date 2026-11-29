# AI pet stories (Viral Har Din)

Each folder is one Short. Inside `story.yaml`: title, hook, description and 5 **scenes**.

## How to make one
1. Open `story.yaml` of a story (e.g. `01-billu-ka-interview`).
2. For each scene, copy the **prompt** into an AI video tool (Kling AI, Dreamina, Krea...), set **9:16 vertical**, ~5 seconds.
   Tip: use the same character text every time so Billu looks the same in every scene.
3. Download each clip and save it in the same folder as `1.mp4`, `2.mp4`, `3.mp4`, `4.mp4`, `5.mp4`.
4. Optional: add `music.mp3` (YouTube Audio Library = safe) for background music.
5. Preview:  `.\run_local.ps1 story stories\01-billu-ka-interview --preview`
6. Schedule: `.\run_local.ps1 story stories\01-billu-ka-interview --every 30`
   Or all ready stories at once: `.\run_local.ps1 story --every 30`

Captions, hook title and an "AI generated" label are added automatically (all text in Hinglish),
and YouTube's AI-disclosure flag is set on upload.

## New story
Copy any folder, rename it, and edit `story.yaml` (keep the same fields). Keep stories funny and wholesome.
