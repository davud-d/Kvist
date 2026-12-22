// Snow on the empty screen, as Claude Code has it for the New Year: far flakes are single braille dots, which move
// by a quarter of a row, near ones are asterisks. It lies under whatever its parent draws after it.
import { Box, Text, useBoxMetrics, type DOMElement } from "ink"
import { useEffect, useRef, useState } from "react"

// A far dot moves about three quarter-rows a second: redrawing more often shows nothing new and costs a tenth of a core.
const TICK_MS = 250
// An empty screen left alone stops redrawing: the flakes hang still until the box is touched.
const STILL_AFTER_MS = 10 * 60 * 1000

interface Layer {
  // Flakes per cell.
  density: number
  // Rows a second.
  speed: number
  // How far a flake sways to each side, in columns.
  sway: number
  // null: a braille dot at the flake's place inside the cell.
  glyph: string | null
  color: string
}

const LAYERS: readonly Layer[] = [
  { density: 0.009, speed: 0.7, sway: 0.8, glyph: null, color: "#8a8f98" },
  { density: 0.004, speed: 1.1, sway: 1.2, glyph: "*", color: "#8a93a3" },
  { density: 0.002, speed: 1.6, sway: 1.6, glyph: "✻", color: "#ffffff" },
]

// The bits of a braille cell, by column and row of the dot.
const DOTS = [[0x01, 0x02, 0x04, 0x40], [0x08, 0x10, 0x20, 0x80]] as const

export interface Flake {
  x: number
  y: number
  char: string
  color: string
}

// A fixed number in 0..1 for flake `n`, so the whole sky is a function of time and needs no state.
function chance(n: number): number {
  const wave = Math.sin(n * 127.1 + 311.7) * 43758.5453
  return wave - Math.floor(wave)
}

export function flakesAt(seconds: number, columns: number, rows: number): Flake[] {
  if (columns < 1 || rows < 1) return []
  return LAYERS.flatMap((layer, depth) =>
    Array.from({ length: Math.round(columns * rows * layer.density) }, (_, i) => {
      const seed = depth * 10_000 + i * 4
      const speed = layer.speed * (0.75 + 0.5 * chance(seed))
      const y = (chance(seed + 1) * rows + seconds * speed) % rows
      const swing = Math.sin(seconds * 0.8 + chance(seed + 2) * Math.PI * 2) * layer.sway
      const x = (chance(seed + 3) * columns + swing + columns) % columns
      const dot = 0x2800 + DOTS[Math.floor((x % 1) * 2) as 0 | 1][Math.floor((y % 1) * 4) as 0 | 1 | 2 | 3]
      return { x: Math.floor(x), y: Math.floor(y), char: layer.glyph ?? String.fromCodePoint(dot), color: layer.color }
    }),
  )
}

// The flakes of each row from left to right, one a cell: the nearer one hides the farther.
export function snowRows(flakes: readonly Flake[], rows: number): Flake[][] {
  const cells = Array.from({ length: rows }, () => new Map<number, Flake>())
  for (const flake of flakes) cells[flake.y]?.set(flake.x, flake)
  return cells.map((row) => [...row.values()].sort((a, b) => a.x - b.x))
}

function SnowRow({ flakes }: { flakes: readonly Flake[] }) {
  return (
    <Text wrap="truncate-end">
      {flakes.length === 0 ? " " : flakes.map((flake, i) => (
        <Text key={flake.x} color={flake.color}>{" ".repeat(flake.x - (i ? flakes[i - 1]!.x + 1 : 0)) + flake.char}</Text>
      ))}
    </Text>
  )
}

// Fills its parent; `hint` stands in the lower right corner.
export function Snow({ hint }: { hint: string }) {
  const layer = useRef<DOMElement>(null)
  const { width, height } = useBoxMetrics(layer)
  const [seconds, setSeconds] = useState(0)
  useEffect(() => {
    const started = Date.now()
    const timer = setInterval(() => {
      const passed = Date.now() - started
      setSeconds(passed / 1000)
      if (passed > STILL_AFTER_MS) clearInterval(timer)
    }, TICK_MS)
    return () => clearInterval(timer)
  }, [])
  return (
    <Box ref={layer} position="absolute" top={0} left={0} width="100%" height="100%" overflow="hidden" flexDirection="column">
      {snowRows(flakesAt(seconds, width, height), height).map((flakes, y) => <SnowRow key={y} flakes={flakes} />)}
      {height > 0 ? (
        <Box position="absolute" bottom={0} right={2}>
          <Text dimColor>{hint}</Text>
        </Box>
      ) : null}
    </Box>
  )
}
