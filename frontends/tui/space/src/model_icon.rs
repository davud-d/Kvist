//! The active model can come through a relay, so match its name before the provider.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Brand {
    Gpt,
    Claude,
    DeepSeek,
    Kimi,
    MiniMax,
    Qwen,
    MiMo,
    Grok,
    Gemini,
    Mistral,
    Meta,
}

fn identify(model: &str, provider: &str) -> Option<Brand> {
    if model.is_empty() {
        return None;
    }
    let name = model.to_ascii_lowercase();
    let leaf = name.rsplit('/').next().unwrap_or_default();
    for part in leaf.split(|c: char| !c.is_ascii_alphanumeric()) {
        let word = part.trim_end_matches(|c: char| c.is_ascii_digit());
        match word {
            "gpt" | "chatgpt" | "codex" => return Some(Brand::Gpt),
            "claude" | "opus" | "sonnet" | "haiku" => return Some(Brand::Claude),
            "deepseek" => return Some(Brand::DeepSeek),
            "kimi" => return Some(Brand::Kimi),
            "minimax" => return Some(Brand::MiniMax),
            "qwen" => return Some(Brand::Qwen),
            "mimo" => return Some(Brand::MiMo),
            "grok" => return Some(Brand::Grok),
            "gemini" => return Some(Brand::Gemini),
            "mistral" | "mixtral" | "codestral" | "ministral" | "magistral" => {
                return Some(Brand::Mistral);
            }
            "llama" => return Some(Brand::Meta),
            _ => {}
        }
    }
    match provider.to_ascii_lowercase().as_str() {
        "chatgpt" => Some(Brand::Gpt),
        "anthropic" | "claude" => Some(Brand::Claude),
        "deepseek" => Some(Brand::DeepSeek),
        "kimi" | "kimi-code" | "moonshot" => Some(Brand::Kimi),
        "minimax" => Some(Brand::MiniMax),
        "qwen" => Some(Brand::Qwen),
        "mimo" => Some(Brand::MiMo),
        "xai" => Some(Brand::Grok),
        "gemini" | "google" => Some(Brand::Gemini),
        "mistral" => Some(Brand::Mistral),
        "meta" => Some(Brand::Meta),
        _ => None,
    }
}

use crate::{mascot, sidebar::fit, state::Session, term, view::put};
use ratatui::{
    buffer::Buffer,
    layout::Rect,
    style::{Color, Style},
};
use std::io::{self, Write};
use std::sync::atomic::{AtomicBool, Ordering};
use unicode_width::UnicodeWidthStr;

static UPLOADED: AtomicBool = AtomicBool::new(false);
const BRANDS: [Brand; 11] = [
    Brand::Gpt,
    Brand::Claude,
    Brand::DeepSeek,
    Brand::Kimi,
    Brand::MiniMax,
    Brand::Qwen,
    Brand::MiMo,
    Brand::Grok,
    Brand::Gemini,
    Brand::Mistral,
    Brand::Meta,
];

impl Brand {
    fn id(self) -> u32 {
        0x4B_4D_00 + self as u32
    }

    fn artwork(self) -> (&'static [u8], &'static str, Color) {
        match self {
            Self::Gpt => (
                include_bytes!("../assets/models/openai.png"),
                "❂",
                Color::Rgb(245, 247, 255),
            ),
            Self::Claude => (
                include_bytes!("../assets/models/claude.png"),
                "✳",
                Color::Rgb(235, 137, 94),
            ),
            Self::DeepSeek => (
                include_bytes!("../assets/models/deepseek.png"),
                "≈",
                Color::Rgb(96, 139, 255),
            ),
            Self::Kimi => (
                include_bytes!("../assets/models/kimi.png"),
                "K",
                Color::Rgb(86, 170, 255),
            ),
            Self::MiniMax => (
                include_bytes!("../assets/models/minimax.png"),
                "∿",
                Color::Rgb(255, 101, 133),
            ),
            Self::Qwen => (
                include_bytes!("../assets/models/qwen.png"),
                "✧",
                Color::Rgb(166, 144, 255),
            ),
            Self::MiMo => (
                include_bytes!("../assets/models/mimo.png"),
                "Mi",
                Color::Rgb(245, 247, 255),
            ),
            Self::Grok => (
                include_bytes!("../assets/models/grok.png"),
                "✕",
                Color::Rgb(245, 247, 255),
            ),
            Self::Gemini => (
                include_bytes!("../assets/models/gemini.png"),
                "✦",
                Color::Rgb(49, 134, 255),
            ),
            Self::Mistral => (
                include_bytes!("../assets/models/mistral.png"),
                "M",
                Color::Rgb(255, 130, 0),
            ),
            Self::Meta => (
                include_bytes!("../assets/models/meta.png"),
                "∞",
                Color::Rgb(0, 124, 246),
            ),
        }
    }
}

pub fn upload(out: &mut impl Write) -> io::Result<()> {
    for brand in BRANDS {
        mascot::upload(out, brand.id(), &term::base64(brand.artwork().0), 2, 1)?;
    }
    out.flush()?;
    UPLOADED.store(true, Ordering::Relaxed);
    Ok(())
}

pub fn forget(out: &mut impl Write) -> io::Result<()> {
    UPLOADED.store(false, Ordering::Relaxed);
    for brand in BRANDS {
        write!(out, "\x1b_Ga=d,d=I,i={},q=2\x1b\\", brand.id())?;
    }
    out.flush()
}

/// Both rows use the same clipping rule. Drop decoration before clipping the model.
pub fn label(
    buf: &mut Buffer,
    area: Rect,
    session: &Session,
    text: &str,
    before: &str,
    style: Style,
) -> usize {
    let width = usize::from(area.width);
    let prefix = before.width();
    let brand = text
        .strip_prefix(before)
        .filter(|s| s.starts_with(&session.model))
        .and_then(|_| identify(&session.model, &session.provider));
    let pictures = UPLOADED.load(Ordering::Relaxed);
    let Some(brand) = brand.filter(|_| prefix + session.model.width() + 3 <= width) else {
        let line = fit(text, width, false);
        put(buf, area.x, area.y, &line, width, style);
        return line.width();
    };
    let (_, symbol, color) = brand.artwork();
    let symbol = if crate::glyphs::glyphs().ellipsis == "..." {
        "*"
    } else {
        symbol
    };
    let cells = if pictures { 2 } else { symbol.width() };
    let x = area.x + prefix as u16;
    let room = width - prefix - cells - 1;
    let suffix = fit(&text[before.len()..], room, false);
    put(buf, area.x, area.y, before, prefix, style);
    if pictures {
        mascot::placeholders(buf, x, area.y, brand.id(), 2, 1);
    } else {
        put(buf, x, area.y, symbol, cells, style.fg(color));
    }
    put(buf, x + cells as u16 + 1, area.y, &suffix, room, style);
    prefix + cells + 1 + suffix.width()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn names_win_over_gateway() {
        for (name, expected) in [
            "openai/gpt-6.3-astra",
            "Claude Opus",
            "deepseek-v4",
            "Kimi K3",
            "MiniMax-M2",
            "Qwen3.5",
            "xiaomi/mimo-v2",
            "grok-4.1",
            "gemini-3-pro",
            "mistral-large-2512",
            "meta-llama/Llama-3.3-70B-Instruct",
        ]
        .into_iter()
        .zip(BRANDS)
        {
            assert_eq!(identify(name, "chatgpt"), Some(expected));
            let img = image::load_from_memory(expected.artwork().0).unwrap();
            assert_eq!((img.width(), img.height()), (64, 64));
        }
        assert_eq!(identify("mimosa", "relay"), None);
        assert_eq!(identify("grokking", "relay"), None);
        assert_eq!(identify("llamafactory", "relay"), None);
        assert_eq!(identify("", "chatgpt"), None);
    }

    #[test]
    fn provider_fallback_and_aliases() {
        assert_eq!(identify("custom-fine-tune", "xai"), Some(Brand::Grok));
        assert_eq!(identify("custom-fine-tune", "gemini"), Some(Brand::Gemini));
        assert_eq!(identify("mixtral-8x7b", "openrouter"), Some(Brand::Mistral));
        assert_eq!(identify("codestral-latest", "mistral"), Some(Brand::Mistral));
        assert_eq!(identify("llama4-scout", "openrouter"), Some(Brand::Meta));
        assert_eq!(identify("custom-fine-tune", "mistral"), Some(Brand::Mistral));
        for brand in BRANDS {
            let symbol = brand.artwork().1;
            assert!(!symbol.is_empty() && symbol.width() <= 2);
        }
    }
}
