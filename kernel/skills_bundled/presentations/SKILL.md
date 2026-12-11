# Presentations

Build the requested deck in the workspace. Start from the person's source material, audience and setting. For a redesign, open the existing slides first and preserve the facts, language, notes and brand elements relevant to the edit. For a talk, put spoken qualifications in notes. For a deck people will read alone, keep the context they need on the page.

## Find the story in the material

Write the sentence the audience should remember or the decision they should make. Sketch the sequence in plain text. Give each slide a working headline and identify the evidence the audience should see while reading it. Read just the headlines in order. Merge two that make the same point. Resolve a vague heading like “Results” by naming the actual finding. For a portfolio or a visual essay, an object name, place or date may be the most honest title.

For example, suppose a library counted 40 evening visits in April and 60 in May after extending its hours. A title like “Evening visits rose from 40 to 60” can carry the whole finding. Set the two counts side by side on one baseline, with the month directly below each. A small caption can say when the hours changed. Two months of attendance alone cannot establish causation. Use the person's actual figures and sources in the deliverable.

## Give this subject a visual identity

Choose one visual decision that comes from the material itself. For a restoration talk, use close crops of tool marks and a full-object reveal. For a service review, enlarge the exact screen or passage where someone gets stuck. For a research talk, a sequence of annotated measurements may carry the entire deck. If you could swap the title and reuse every image for another subject, revisit the images.

Lay out a content-heavy slide and a quiet slide before extending the system. Use the actual longest headline and representative data. Establish shared margins, a title position, a small type scale and a recurring use for the accent colour. Match the supplied template when one exists. For a new widescreen talk, try 36–48 pt titles and 22–28 pt body text as a starting point. Check the longest line and glyph coverage in the actual presentation language.

- Choose the largest element by asking what the audience needs to examine. Crop a photograph around that detail. Keep text off a busy area or give it its own column. Use supplied photographs, diagrams or screenshots where they show something specific.
- Align comparable things. Give before/after images the same crop and scale. For a chart, label the relevant series beside the mark, include units and timeframe, and use a zero baseline for bars. Use a table when the audience needs exact lookup.
- Vary density with the story. A single image can introduce an object, a magnified detail can explain it, and a compact comparison can show what changed. Keep recurring elements in place so the audience can follow each transition.
- Remove anything that merely signals “designed”: an eyebrow repeating the title, an icon above each bullet, a row of indistinguishable cards, or a gradient behind an unrelated stock illustration. Spend the recovered space on the evidence. End on the actual decision, result or image the audience should retain.

## Build and inspect the file

Honor the requested format. When none is specified, prefer an editable widescreen PPTX. Use the project's existing slide generator, a locally available PowerPoint writer such as python-pptx or PptxGenJS, or an installed presentation editor. Keep titles, labels, charts and tables editable where the format supports them. Embed images and use fonts available on the intended machine. For an HTML deck, check slide navigation and print pagination. Deliver the requested artifact even when the build uses an intermediate format.

Open or render the **exported file**. For example, with LibreOffice and Poppler available, convert a PPTX with `soffice --headless --convert-to pdf --outdir PREVIEW_DIR DECK.pptx`, then render its pages with `pdftoppm -scale-to 1440 -png PREVIEW_DIR/DECK.pdf PREVIEW_DIR/slide`. Substitute actual paths and use a fresh preview directory. Keep build previews separate from the deliverable.

1. Look at all pages as thumbnails. Can you spot the main subject of each slide? Does a sequence of identical silhouettes hide changes in the story?
2. Inspect each slide at presentation size. Check for cut-off text, awkward wraps, font substitution, cropped subjects, misleading chart scales and labels lost against the background. Check figures and captions against the supplied source.
3. Fix the offending composition, then render again. Split crowded content or tighten the headline before shrinking type. Verify page count and order, and link the final file. If a renderer or visual inspection is unavailable, say exactly which check was possible.
