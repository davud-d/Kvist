// Line diff for the edit block, the same rules as OpenCode's frontend
// (`frontends/tui/ink/diff.ts`): a common prefix and suffix are peeled off
// first, only the changed middle goes through a line LCS, and three lines of
// context stay around each change.

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Ctx,
    Del,
    Add,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DiffRow {
    pub kind: Kind,
    pub text: String,
    pub old_no: Option<usize>,
    pub new_no: Option<usize>,
}

/// One row of the side-by-side view: indexes into the diff rows.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SplitRow {
    pub left: Option<usize>,
    pub right: Option<usize>,
}

/// A 500x500 middle is the most a quadratic table may cover; beyond it the
/// whole middle is shown as removed-then-added, which is still correct.
const MAX_LCS_CELLS: usize = 250_000;
pub const CONTEXT: usize = 3;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum OpKind {
    Ctx,
    Del,
    Add,
}

// "a\nb\n" is two lines and "" is none, so a trailing newline adds no phantom row.
fn lines_of(text: &str) -> Vec<String> {
    if text.is_empty() {
        return Vec::new();
    }
    let normalized = text.replace("\r\n", "\n").replace('\r', "\n");
    let mut lines: Vec<String> = normalized.split('\n').map(str::to_string).collect();
    if lines.last().is_some_and(String::is_empty) {
        lines.pop();
    }
    lines
}

fn common_prefix(a: &[String], b: &[String]) -> usize {
    let mut n = 0;
    while n < a.len() && n < b.len() && a[n] == b[n] {
        n += 1;
    }
    n
}

fn common_suffix(a: &[String], b: &[String], limit: usize) -> usize {
    let mut n = 0;
    while n < limit && a[a.len() - 1 - n] == b[b.len() - 1 - n] {
        n += 1;
    }
    n
}

fn replace_all(a: &[String], b: &[String]) -> Vec<(OpKind, String)> {
    let mut ops: Vec<(OpKind, String)> = Vec::with_capacity(a.len() + b.len());
    ops.extend(a.iter().map(|text| (OpKind::Del, text.clone())));
    ops.extend(b.iter().map(|text| (OpKind::Add, text.clone())));
    ops
}

fn diff_middle(a: &[String], b: &[String]) -> Vec<(OpKind, String)> {
    if a.is_empty() || b.is_empty() || a.len() * b.len() > MAX_LCS_CELLS {
        return replace_all(a, b);
    }
    let width = b.len() + 1;
    // lcs[i * width + j] is the LCS length of a[i:] and b[j:].
    let mut lcs = vec![0u32; (a.len() + 1) * width];
    for i in (0..a.len()).rev() {
        for j in (0..b.len()).rev() {
            lcs[i * width + j] = if a[i] == b[j] {
                lcs[(i + 1) * width + j + 1] + 1
            } else {
                lcs[(i + 1) * width + j].max(lcs[i * width + j + 1])
            };
        }
    }
    let mut ops = Vec::new();
    let (mut i, mut j) = (0usize, 0usize);
    while i < a.len() && j < b.len() {
        if a[i] == b[j] {
            ops.push((OpKind::Ctx, a[i].clone()));
            i += 1;
            j += 1;
        } else if lcs[(i + 1) * width + j] >= lcs[i * width + j + 1] {
            ops.push((OpKind::Del, a[i].clone()));
            i += 1;
        } else {
            ops.push((OpKind::Add, b[j].clone()));
            j += 1;
        }
    }
    while i < a.len() {
        ops.push((OpKind::Del, a[i].clone()));
        i += 1;
    }
    while j < b.len() {
        ops.push((OpKind::Add, b[j].clone()));
        j += 1;
    }
    ops
}

/// Rows of the diff, with `context` unchanged lines before and after each
/// change. Numbers start at `first_line` on both sides: everything above the
/// replaced block is identical in the old and the new file.
pub fn diff_lines(old: &str, new: &str, first_line: usize, context: usize) -> Vec<DiffRow> {
    let a = lines_of(old);
    let b = lines_of(new);
    let head = common_prefix(&a, &b);
    if head == a.len() && head == b.len() {
        return Vec::new();
    }
    let tail = common_suffix(&a, &b, a.len().min(b.len()).saturating_sub(head));
    let ops = diff_middle(&a[head..a.len() - tail], &b[head..b.len() - tail]);

    let mut rows: Vec<DiffRow> = Vec::new();
    let mut old_no = first_line + head.saturating_sub(context);
    let mut new_no = old_no;
    fn both(rows: &mut Vec<DiffRow>, text: &str, old_no: &mut usize, new_no: &mut usize) {
        rows.push(DiffRow { kind: Kind::Ctx, text: text.to_string(), old_no: Some(*old_no), new_no: Some(*new_no) });
        *old_no += 1;
        *new_no += 1;
    }
    for text in &a[head.saturating_sub(context)..head] {
        both(&mut rows, text, &mut old_no, &mut new_no);
    }
    for (kind, text) in ops {
        match kind {
            OpKind::Ctx => both(&mut rows, &text, &mut old_no, &mut new_no),
            OpKind::Del => {
                rows.push(DiffRow { kind: Kind::Del, text, old_no: Some(old_no), new_no: None });
                old_no += 1;
            }
            OpKind::Add => {
                rows.push(DiffRow { kind: Kind::Add, text, old_no: None, new_no: Some(new_no) });
                new_no += 1;
            }
        }
    }
    let end = (a.len() - tail + context).min(a.len());
    for text in &a[a.len() - tail..end] {
        both(&mut rows, text, &mut old_no, &mut new_no);
    }
    rows
}

/// Rows of an append: the tail of the existing file as grey context both
/// above and below the added lines, as if the context were pushed apart for
/// them.
pub fn append_rows(before: &[String], content: &str) -> Vec<DiffRow> {
    let added = lines_of(content);
    if added.is_empty() {
        return Vec::new();
    }
    let mut rows = Vec::with_capacity(before.len() * 2 + added.len());
    for text in before {
        rows.push(DiffRow { kind: Kind::Ctx, text: text.clone(), old_no: None, new_no: None });
    }
    for text in added {
        rows.push(DiffRow { kind: Kind::Add, text, old_no: None, new_no: None });
    }
    for text in before {
        rows.push(DiffRow { kind: Kind::Ctx, text: text.clone(), old_no: None, new_no: None });
    }
    rows
}

/// Side-by-side: a run of removals sits opposite the run of additions that
/// follows it, line for line; the shorter side is left empty.
pub fn pair_rows(rows: &[DiffRow]) -> Vec<SplitRow> {
    let mut out = Vec::new();
    let mut i = 0;
    while i < rows.len() {
        if rows[i].kind == Kind::Ctx {
            out.push(SplitRow { left: Some(i), right: Some(i) });
            i += 1;
            continue;
        }
        let mut dels = Vec::new();
        let mut adds = Vec::new();
        while i < rows.len() && rows[i].kind != Kind::Ctx {
            if rows[i].kind == Kind::Del {
                dels.push(i);
            } else {
                adds.push(i);
            }
            i += 1;
        }
        for k in 0..dels.len().max(adds.len()) {
            out.push(SplitRow { left: dels.get(k).copied(), right: adds.get(k).copied() });
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn shape(rows: &[DiffRow]) -> Vec<String> {
        rows.iter()
            .map(|row| {
                let mark = match row.kind {
                    Kind::Ctx => ' ',
                    Kind::Del => '-',
                    Kind::Add => '+',
                };
                format!("{mark}{}", row.text)
            })
            .collect()
    }

    #[test]
    fn a_changed_line_keeps_three_lines_of_context() {
        let rows = diff_lines("a\nb\nc", "a\nB\nc", 10, CONTEXT);
        assert_eq!(shape(&rows), [" a", "-b", "+B", " c"]);
        assert_eq!((rows[0].old_no, rows[0].new_no), (Some(10), Some(10)));
        assert_eq!(rows[1].old_no, Some(11));
        assert_eq!(rows[2].new_no, Some(11));
    }

    #[test]
    fn an_insertion_shows_three_grey_lines_before_and_only_green_after() {
        let old = "one\ntwo\nthree\nfour\nfive\n";
        let new = "one\ntwo\nthree\nfour\nfive\nsix\n";
        let rows = diff_lines(old, new, 1, CONTEXT);
        assert_eq!(shape(&rows), [" three", " four", " five", "+six"]);
        assert!(rows.iter().all(|row| row.kind != Kind::Del));
    }

    #[test]
    fn empty_sides_and_equal_files() {
        assert_eq!(shape(&diff_lines("", "x\ny", 1, CONTEXT)), ["+x", "+y"]);
        assert_eq!(shape(&diff_lines("x\ny", "", 1, CONTEXT)), ["-x", "-y"]);
        assert!(diff_lines("a\nb", "a\nb", 1, CONTEXT).is_empty());
        assert!(diff_lines("", "", 1, CONTEXT).is_empty());
    }

    #[test]
    fn windows_newlines_are_ignored() {
        assert_eq!(shape(&diff_lines("a\r\nb\r\nc", "a\nB\nc", 1, CONTEXT)), [" a", "-b", "+B", " c"]);
    }

    #[test]
    fn rows_pair_removals_against_additions_and_fill_the_short_side() {
        let rows = diff_lines("a\nb\nc\nd", "a\nB\nC\nd", 1, CONTEXT);
        let pairs = pair_rows(&rows);
        let show = |row: Option<usize>| row.map_or("", |i| rows[i].text.as_str());
        let rendered: Vec<String> = pairs.iter().map(|pair| format!("{}|{}", show(pair.left), show(pair.right))).collect();
        assert_eq!(rendered, ["a|a", "b|B", "c|C", "d|d"]);

        let deleted = diff_lines("a\nb\nc", "a\nc", 1, CONTEXT);
        let pairs = pair_rows(&deleted);
        let show = |row: Option<usize>| row.map_or("", |i| deleted[i].text.as_str());
        let rendered: Vec<String> = pairs.iter().map(|pair| format!("{}|{}", show(pair.left), show(pair.right))).collect();
        assert_eq!(rendered, ["a|a", "b|", "c|c"]);
    }

    #[test]
    fn append_rows_put_the_file_tail_above_and_below_the_additions() {
        let before: Vec<String> = ["three", "four", "five"].iter().map(|s| s.to_string()).collect();
        let rows = append_rows(&before, "six\nseven\n");
        assert_eq!(shape(&rows), [" three", " four", " five", "+six", "+seven", " three", " four", " five"]);
        assert!(append_rows(&before, "").is_empty());
    }

    #[test]
    fn a_large_middle_falls_back_to_removed_then_added() {
        let a: Vec<String> = (0..600).map(|n| format!("a{n}")).collect();
        let b: Vec<String> = (0..600).map(|n| format!("b{n}")).collect();
        let rows = diff_lines(&a.join("\n"), &b.join("\n"), 1, CONTEXT);
        assert_eq!(rows.iter().filter(|r| r.kind == Kind::Del).count(), 600);
        assert_eq!(rows.iter().filter(|r| r.kind == Kind::Add).count(), 600);
    }
}
