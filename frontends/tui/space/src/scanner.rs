// The "running" scanner of the OpenCode frontend (src/oc/tui/ui/spinner.ts
// there), in white and grey: a head runs to the right end, waits, runs back and
// waits, with a trail fading behind it.

use std::time::Duration;

pub const WIDTH: u16 = 8;

const FRAME: u128 = 40;
const HOLD_END: usize = 9;
const HOLD_START: usize = 30;
/// Grey levels of the head and the trail behind it.
const TRAIL: [u8; 6] = [255, 225, 165, 120, 90, 72];
/// A resting cell at the full strength of its fade.
const REST: f32 = 100.0;

/// For each cell: whether the trail is on it, and its grey level.
pub fn cells(elapsed: Duration) -> [(bool, u8); WIDTH as usize] {
    let width = usize::from(WIDTH);
    let cycle = width + HOLD_END + (width - 1) + HOLD_START;
    let frame = (elapsed.as_millis() / FRAME) as usize % cycle;
    let back = width + HOLD_END;
    // Where the head is, whether it runs rightwards, how long it has waited, and how bright resting cells are.
    let (head, forward, held, fade) = if frame < width {
        (frame, true, 0, frame as f32 / (width - 1) as f32)
    } else if frame < back {
        (width - 1, true, frame - width, 1.0 - (frame - width) as f32 / HOLD_END as f32)
    } else if frame < back + width - 1 {
        let step = frame - back;
        (width - 2 - step, false, 0, step as f32 / (width - 2) as f32)
    } else {
        let waited = frame - back - (width - 1);
        (0, false, waited, 1.0 - waited as f32 / HOLD_START as f32)
    };
    let rest = (REST * (0.3 + 0.7 * fade.min(1.0))) as u8;
    std::array::from_fn(|cell| {
        let behind = if forward { head as isize - cell as isize } else { cell as isize - head as isize };
        // While the head waits, the trail drains into it.
        let place = usize::try_from(behind).ok().map(|behind| behind + held);
        place.and_then(|place| TRAIL.get(place)).map_or((false, rest), |level| (true, *level))
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_head_leads_its_trail_both_ways() {
        let right = cells(Duration::from_millis(40 * 5));
        assert_eq!((right[5], right[4], right[6].0), ((true, 255), (true, 225), false));
        let left = cells(Duration::from_millis(40 * (8 + 9 + 2)));
        assert_eq!((left[4], left[5], left[3].0), ((true, 255), (true, 225), false));
    }

    #[test]
    fn a_long_wait_empties_the_trail() {
        assert!(cells(Duration::from_millis(40 * (8 + 8))).iter().all(|(lit, _)| !lit));
    }
}
