# Story and the spec

Read before building any film over about 15 s that tells something: a launch or
promo, an explainer, an announcement, a recap, a clip made from photos or
screenshots. Skip it for an edit of existing footage with its own story, for
captions on a talking head, and for a single short idea (one line of type, one
product shot), where the request is the story. When the person gave a script, a
storyboard or a reference film, follow theirs.

Most weak films are motion around no story: a list of features, three cards, a
logo, a web address. Good motion cannot rescue that, and plain motion around a
real story is watchable.

## 1. The one thing

Write these down before anything else.

- **What it is, in one line**, in the viewer's words: "you can now…", the single
  idea an explainer must land, what changed and why it matters. A whole release
  is not one thing: take its headline.
- **What the viewer remembers** an hour later, in their words, not the slogan.
- **One viewer doing one real task**, from the moment they need it to the result.
  That task is the spine, and one real piece of data (a file, a query, a photo, a
  number, a sentence) travels through it from the first shot to the payoff. An
  explainer's spine is one concrete example worked through.
- **Facts apart from choices.** What the thing does, real numbers, real names and
  labels come from the source: the person's words, the site, the docs, the
  footage. The angle, tone and look are yours. What the source does not say stays
  unsaid: "40 minutes to 2" is not "20× faster"; an example number is marked as an
  example; a screen you cannot get is a labelled placeholder, not a drawn fake.

## 2. Three storylines, then one

Write three, as three different films, not three titles on one film. Sketch five
or more one-line ideas first, each pairing a device with a form from the tables
below; drop what the subject cannot carry; keep the three that differ most, and
make one of them the bold one you would not have picked first. Each says:

- its name, device and form, and in two sentences what the viewer sees and feels;
- the first two seconds, exactly;
- its beats in one line (`hook → … → end`);
- its look in one line: ground, type, one material or treatment, taken from the
  subject or the brand;
- its sound in one line: the bed's feel and tempo, where the music changes, which
  actions get effects, or silence and why.

They are words: build nothing for any of them before one is chosen. Ask with
`ask_user`, your recommendation first with its reason in one clause. A mix ("A's
opening with C's ending") is one storyline. Save all three in `video/STORYLINES.md`
so a later turn can switch.

| Device | What the viewer sees |
| --- | --- |
| A moment in someone's day | a person, a time, the message that creates the need ("the launch is tomorrow") |
| The result first | the finished output plays, then the film shows where it came from |
| Life before and after | the old way as a scene (twelve tabs, a pile of paper), then the new way |
| One object across places | the thing being made travels from one app or room into the product |
| A number that lands | one real number earned by a scene, then made physical |
| A question with the input in it | "what if your ⟨photo⟩ could…", the blank filled by a real input |
| Type carries the argument | large kinetic lines that cut on the music, no other picture |
| The object is the explanation | a machine, map or model whose working is the idea; the camera tours it |

| Form | What the viewer sees |
| --- | --- |
| Cut on the beat | hard cuts on the music; type and colour fields change every bar |
| One frame that rebuilds | a single composition keeps rearranging and never leaves the frame |
| Object to object | every shot ends on the thing that opens the next one |
| Match cuts | one shape holds while everything around it changes |
| Split to one | several panes play at once, then collapse into the one that matters |
| Real footage with type | the person's own footage carries it; type marks the beats |

A pitch where all three are plain cuts between title cards has not tried the forms.

## 3. The hook

The first two seconds carry the most; frame 0 is the thumbnail. Open on the thing
working on something recognisable, on the moment that creates the need, on a
question with the input inside it, or on the problem itself. Then let the old way
fail on screen before the product or idea brings relief. A blinking cursor in an
empty prompt box as the opener is the tell of a generated film; as a step a few
seconds in, it is fine.

## 4. Beats

A common shape for a 30–40 s promo; scale it and let the device bend it:

| Beat | Share | Job |
| --- | --- | --- |
| Hook | ~8 % | the world and the need, or the thing already working |
| Tension | ~12 % | the old way failing on screen |
| Reveal | ~8 % | the product or idea named, about a quarter in |
| Proof | ~40 % | the real task as 3–6 verbs (paste, pick, watch it build, send), one shot each |
| Payoff | ~20 % | the result arrives: the biggest moment, once, 60–80 % in |
| Claim | ~8 % | the one thing, in one line |
| End | ~8 % | the name and the next step land and hold 2–3 s |

An explainer: question → the example → each step growing the picture → the answer
→ the one idea in one line, no brand card unless asked. A recap asks one question
first so every piece answers it. Length follows the story: a feature film is
usually 20–45 s; a length in the request is a range, never padded with slow motion.

## 5. Words on screen and in the voice

- A title is at most 6 words a line, one line on screen at a time, no trailing
  period; an explainer's line may run to about 10 words.
- Show, don't list: no bullet slides. When similar things repeat, each gets its own
  picture.
- Real numbers only, from the source, rounded the same way everywhere, with a small
  source line when it matters.
- Never "Introducing", "Meet" or the logo as the first line (after the problem,
  "Introducing X" is fine); never "unlock", "seamless", "supercharge",
  "game-changing", "effortless", "in seconds" unless measured. Russian has the same
  family: «революционный», «уникальный», «новый уровень», «всего в один клик».
- Read the lines alone: a stranger gets the point. Watch the pictures with the
  words covered: they tell the same story.
- A voiceover only when asked or when the source is spoken; then the screen never
  repeats the spoken sentence word for word. Text-to-speech reads about 2.2–2.5
  words a second: a 30 s film holds about 65 spoken words, a scene about 15–20.
  A script longer than its pictures makes them drag; cut the script.

## 6. The look

Left alone, the same brief produces the same look every time, and banning that
look only moves it to the next default. Outside input breaks it, in this order:
the project's design file (`DESIGN.md`, `design.md`, a theme or tokens file: take
its colours and fonts exactly), the brand's own site or files, a reference the
person gave, the subject's own world (its era, materials, documents, where it is
shown).

A reference film gives its grammar, never its content: shot lengths, how titles
enter and leave, the transitions, the palette's roles, type scale and weight.
Write down what you measured from it (`check.py` on the reference gives its cuts
and shot lengths) apart from what you guessed.

A look holds together when it is the rules of one medium, not a palette. A
risograph look, for example: paper as one flat colour with fibre noise, ink A for
every word that must be read, ink B as one bright accent with one focus a frame,
a 3 px misregistration, gradients as halftone dots; and the motion comes from the
medium too: printed plate by plate, not faded in. Name the medium and its parts,
what each may carry, and how it moves.

Video facts: a full-frame dark gradient bands after H.264 (use a solid, a radial
glow, or 10-bit and grain); an accent under about 15 % opacity disappears in
compression; a 1 px line or a soft 6 % shadow from a web page vanishes on a phone.

## 7. The spec

Adjectives are where the default look lives: "premium, modern, clean" leaves every
choice to habit. Before building, write `video/SPEC.md`, a director's brief to
yourself with a number wherever you would have written an adjective. Build from
it, check against it, change it when the review changes the film.

```text
GOAL:    what the viewer feels or does at the end, one sentence
OUTPUT:  W x H, fps, length range, platform, loudness target
TIME:    seconds x fps = frames; BPM and frames per beat when there is music
LOOK:    ground (hex, texture and amount), ink, one accent and where it may appear;
         display face file + weight + size as % of height + tracking; body face the same;
         the medium and its parts; grain %, vignette %, shadow offset/blur/opacity
MOTION:  eases by role (enter, move, exit, camera); durations and staggers in frames
SHOTS:   one line per shot: frame range, the one move, what the viewer reads (and for how long),
         the sound, how it hands off to the next shot
SOUND:   bed (file, licence, entry point, BPM), effects and their causes, voice, levels
BANNED:  the defaults from the list below this film must avoid, plus its own
QA:      the frames to check and what each must show
```

| The word | Becomes |
| --- | --- |
| premium | one material with numbers: matte paper at 2 % grain, a product on a seamless sweep with a soft contact shadow at 55 % |
| modern | a camera and a type system: one 30-frame push on one ease, display type at 9 % of the height, −2 % tracking |
| clean | a grid and a ration: 96 px margins, the accent on one word per shot, at most two faces |
| dynamic | cuts on the beat, a layout change every bar (4 beats), one hero move per shot |
| cinematic | a lens and a light: 2.39:1 or 1.85:1 framing inside the frame only if the story earns it, 6 % vignette, 24 fps |
| warm, friendly | a palette from a real material (paper, wood, skin tones), rounded face at a heavy weight, slower holds |

Composition numbers: the hero of a shot fills at least 40 % of the frame's height
or width (a small thing in the middle of an empty frame is not a shot: push in,
crop, or give it a world). One hero move per shot; a secondary move travels about
half as far and starts 100–200 ms later; everything else holds still. Something
new every 2–4 s. An information card (a number, a step) is readable within about
2.5 s, then holds, so any paused frame reads as a finished poster.

## 8. Banned by default

These are where generated video lands when nothing is decided. Each is banned unless
the brand's own material or the person's reference uses it, and then only as they
use it:

- a black or navy void as the ground with small elements floating in its middle;
- glow, bloom, neon, lens flares, glowing orbs and rings, floating particles, light leaks;
- purple or blue gradients, mesh gradients, glass cards;
- a cream paper ground with a serif display, italic accent words, "01 / 02" labels and
  small monospace capitals;
- everything centred; everything fading in at once; every element fading and sliding up;
- text that moves while it is read; titles that keep drifting after they land;
- frame borders, corner brackets, HUD readouts and fake timecodes as decoration;
- three cards in a row, KPI grids, a title over a dimmed screenshot;
- the logo docked in a corner; the logo as the first frame;
- a slow zoom on every still; a crossfade between every two shots;
- a whoosh on every cut; a stock "inspiring" bed; a synthetic voice nobody asked for;
- generated pictures standing in for real things, or carrying text.

After the first render, name every default it fell into anyway, from this list or
not, add each to the film's BANNED line, and fix them. The list grows with every film.
