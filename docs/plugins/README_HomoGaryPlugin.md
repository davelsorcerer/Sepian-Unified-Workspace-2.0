# HomoGaryPlugin

**DNA Labs · HoMo Games** presents *Gary the Crystal Grabber* — a third-person
3D cave adventure about a grumpy rock creature, a cave full of crystals, and a
sorcerer's apprenticeship.

Gary (a.k.a. Eddie) has to collect all 18 crystals to build enough magic to
impress **The Sorcerer Davel** and become his apprentice. **Will I, the Not-AI**
— the magicless son of **Sorceress Even Eva**, Davel's ally — keeps swooping in
to steal crystals back off the count, and leaves a taunt about his mother on
the way out.

### Commands

* `play`: Opens the game in the default browser.
* `status`: Returns the game's path, size and level shape (ledges, crystals,
  grumps), plus the controls.
* `path`: Prints the absolute path of the bundled HTML file.

### Usage

Ask Sepian to "play Gary" or call the plugin directly:

```python
from plugins.homo_gary_plugin import HomoGaryPlugin

plugin = HomoGaryPlugin()
plugin.execute("play", {})
print(plugin.execute("status", {})["crystals_total"])   # 18
```

### Controls

`W` `A` `S` `D` or the arrow keys move Gary through the cave, `Space` jumps
(hold for a little more height), and `R` restarts after a win or a death.

### The world

The whole game is one self-contained HTML file: a small WebGL renderer written
for this game, no libraries, no build step and no network access. Gary and the
grumps are crystal creatures built from faceted shards with glowing cores and
eyes; Will I, the thief, is a box-built winged creature. Every floating ledge
is also an old man's house with no walls - a plank porch, four posts, a roof
and a bearded old man rocking in his chair - so landing on a platform means
landing in somebody's front room. The cave is built from floating islands,
stone ledges, rock pillars, drifting dust and glowing crystals.

Past the third ledge stands a door under a "Guy's Not a Mansion" sign. Walking
into it plays a short interior scene: lava lamps, a bowl of wax fruit labelled
"wax fruit", a bed on one wall and, on the wall opposite it, a big TV showing
"Screen Shot Taken" with two closed doors to its right, while a party stands
around watching it. The party then files out through the
door, and the goal - everyone leaves to Davel's - completes. There are 18 crystals — 12 hover over ledges and 6 sit on
the cave floor — with 7 grumps patrolling the islands.

### Files

* `plugins/homo_gary_plugin.py` — the launcher plugin.
* `plugins/gary_the_crystal_grabber.html` — the whole game, one file: WebGL
  rendering, procedural level, third-person camera, screen shake, WebAudio
  sounds. No libraries, no build step, no network access.

Set the `game_path` config key if you want the plugin to launch a copy
somewhere other than the bundled file.
