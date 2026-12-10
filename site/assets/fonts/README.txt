kvist.site webfonts
===================

Two families, each cut into a Latin and a Cyrillic file so a page that never
sets Cyrillic never downloads it (unicode-range in src/base.css). The
@font-face rules live in src/base.css; nothing here is loaded by name.

Kvist Serif and Kvist Display: Literata
---------------------------------------
Literata 3.103 by TypeTogether, the variable fonts from the Google Fonts
repository (ofl/literata: Literata[opsz,wght].ttf and
Literata-Italic[opsz,wght].ttf). SIL Open Font License 1.1, full text in
OFL-literata.txt. Copyright 2017 The Literata Project Authors
(https://github.com/googlefonts/literata).

Five static instances, cut with fontTools' varLib.instancer and then subset
with fontTools.subset (flavor woff2, all layout features, no hinting,
desubroutinized):

  text-400      opsz 16, wght 400, roman     body text
  text-400i     opsz 16, wght 400, italic    captions, terms in italic
  text-600      opsz 16, wght 600, roman     run-in terms, strong
  display-500   opsz 60, wght 500, roman     the word "Kvist", headings
  display-500i  opsz 60, wght 500, italic    section numbers, the masthead

Static rather than variable: five instances of two scripts cost less than
one variable file per style, and the page preloads only two of them.

Latin unicode-range:
  U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC,
  U+2000-206F, U+2074, U+20AC, U+20BD, U+2122, U+2190-2199, U+2212, U+2215,
  U+2248, U+2260, U+2264-2265, U+00D7, U+FEFF, U+FFFD
Cyrillic unicode-range:
  U+0301, U+0400-045F, U+0490-0491, U+04B0-04B1, U+2116

The fallback: until Literata arrives, Georgia stands in at Literata's widths
(size-adjust, ascent-override and descent-override in src/base.css). The
numbers were measured over the page's own copy (src/i18n/*.json): the sum of
the advance widths of its letters in Literata divided by the same sum in
Georgia, Latin and Cyrillic apart, for each face.

Sizes (bytes):
  kvist-serif-latin-text-400.woff2        29976
  kvist-serif-latin-text-400i.woff2       30020
  kvist-serif-latin-text-600.woff2        31324
  kvist-serif-latin-display-500.woff2     31512
  kvist-serif-latin-display-500i.woff2    31804
  kvist-serif-cyrillic-text-400.woff2     15384
  kvist-serif-cyrillic-text-400i.woff2    15592
  kvist-serif-cyrillic-text-600.woff2     15900
  kvist-serif-cyrillic-display-500.woff2  15816
  kvist-serif-cyrillic-display-500i.woff2 16092

Kvist Mono: JetBrains Mono
--------------------------
JetBrains Mono 2.304 (static Regular and Bold), SIL Open Font License 1.1,
full text in OFL.txt. Copyright 2020 The JetBrains Mono Project Authors
(https://github.com/JetBrains/JetBrainsMono).

Subset with fontTools.subset the same way:
  Latin:    U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA,
            U+02DC, U+2000-206F, U+2074, U+20AC, U+2122, U+2191, U+2193,
            U+2212, U+2215, U+FEFF, U+FFFD, U+2500-257F, U+2580-259F,
            U+25A0-25FF, U+2022, U+00B7, U+2026, U+2190-2199, U+2713,
            U+2717, U+25CF, U+25CB
  Cyrillic: U+0301, U+0400-045F, U+0490-0491, U+04B0-04B1, U+2116

  kvist-mono-latin-400.woff2       26112
  kvist-mono-latin-700.woff2       26836
  kvist-mono-cyrillic-400.woff2     5416
  kvist-mono-cyrillic-700.woff2     5508
