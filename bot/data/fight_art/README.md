# What the fights' GIFs are drawn with

Made by `python -m scripts.make_fight_art "<clone of Open Duelyst>"` for
`bot/fight_gif.py`. Don't edit these images by hand: run the script again.

- one image per creature, named like its card: its poses in a row (rest,
  attack, death, hit), 48 colors, color 0 transparent, where each one is in
  the PNG's own `poses` text;
- `land_<key>.png`: the seven lands' backdrops (384 x 216, 60 colors);
- `spark.png`, `spark_crit.png`: the hits.

Everything comes from [Open Duelyst](https://github.com/open-duelyst/duelyst)
(units, maps, fx), released by Counterplay Games under CC0 1.0: free to use,
change and share, no credit required.
