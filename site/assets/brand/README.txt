Kvist's own pictures, made once from the repository's art; nothing here is drawn for the site.

icon.svg, favicon.png, icon-256.png   branding/icon.svg, branding/icon-64.png, branding/icon-256.png, copied
squirrel.webp    frontends/tui/ink/mascot/frames/frame_6.png with its flat background
                 flood-filled away, trimmed, 480 px wide:
                   magick frame_6.png -fuzz 6% -fill none -draw "color 0,0 floodfill" -trim +repage \
                     -resize 480x -quality 90 -define webp:alpha-quality=100 squirrel.webp
valley.webp      the film's desktop picture, frontends/tui/ink/backdrop/kvist-sunset-valley-squirrel-16x9.png:
                   magick kvist-sunset-valley-squirrel-16x9.png -resize 1280x -quality 60 valley.webp
og.jpg           the social card, the same picture cut to 1200x630:
                   magick kvist-sunset-valley-squirrel-16x9.png -resize 1200x -gravity center \
                     -crop 1200x630+0+0 +repage -quality 80 og.jpg
