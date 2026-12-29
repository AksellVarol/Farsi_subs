//! tinyasr-cli: speech to text with tinyasr (GPL-3.0-or-later, https://github.com/dkaraush/tinyasr).
//! Audio is raw 16 kHz mono f32 little endian (ffmpeg -f f32le -ac 1 -ar 16000).
//!   tinyasr-cli lid <tinylid.bin> <silero_vad.onnx> <audio.f32> [candidates,comma,separated]
//!       prints "<lang> <probability>" (or "none 0")
//!   tinyasr-cli asr <model.tzf> <silero_vad.onnx> <audio.f32> <lang> [context.txt]
//!       prints one JSON array of words per decoded piece: [{"text":..,"start":..,"end":..,"join":..},...]
use std::io::{Read, Write};

fn threads() -> usize {
    std::thread::available_parallelism().map(|n| n.get()).unwrap_or(2)
}

fn esc(s: &str) -> String {
    let mut o = String::with_capacity(s.len() + 2);
    for c in s.chars() {
        match c {
            '"' => o.push_str("\\\""),
            '\\' => o.push_str("\\\\"),
            '\n' => o.push_str("\\n"),
            '\r' => o.push_str("\\r"),
            '\t' => o.push_str("\\t"),
            c if (c as u32) < 0x20 => o.push_str(&format!("\\u{:04x}", c as u32)),
            c => o.push(c),
        }
    }
    o
}

fn read_f32(path: &str, max_samples: usize) -> Vec<f32> {
    let mut f = std::fs::File::open(path).expect("audio file");
    let mut buf = Vec::new();
    std::io::Read::by_ref(&mut f).take((max_samples * 4) as u64).read_to_end(&mut buf).expect("read audio");
    buf.chunks_exact(4).map(|b| f32::from_le_bytes([b[0], b[1], b[2], b[3]])).collect()
}

fn main() {
    let a: Vec<String> = std::env::args().collect();
    if a.len() < 5 {
        eprintln!("usage: tinyasr-cli lid <tinylid.bin> <vad.onnx> <audio.f32> [cands] | asr <model.tzf> <vad.onnx> <audio.f32> <lang> [context.txt]");
        std::process::exit(2);
    }
    match a[1].as_str() {
        "lid" => {
            let mut m = tinyasr::lid::Model::from_file(&a[2]).unwrap_or_else(|e| { eprintln!("lid load: {e}"); std::process::exit(1) });
            let vad = std::fs::read(&a[3]).expect("vad file");
            m.set_vad(&vad).unwrap_or_else(|e| { eprintln!("lid vad: {e}"); std::process::exit(1) });
            m.set_threads(threads());
            // ten minutes are plenty: only the first 30 s of speech are used
            let audio = read_f32(&a[4], 16_000 * 600);
            let cands: Vec<&str> = a.get(5).map(|s| s.split(',').filter(|x| !x.is_empty()).collect()).unwrap_or_default();
            match m.detect(&audio, &cands) {
                Some((l, p)) => println!("{l} {p:.3}"),
                None => println!("none 0"),
            }
        }
        "asr" => {
            if a.len() < 6 { eprintln!("asr needs a language"); std::process::exit(2); }
            let mut m = tinyasr::Models::load_file(&a[2], &a[3]).unwrap_or_else(|e| { eprintln!("model load: {e}"); std::process::exit(1) });
            m.set_threads(threads());
            let mut t = tinyasr::Transcription::new(&m, &a[5], tinyasr::DEFAULT_BEAM).unwrap_or_else(|e| { eprintln!("{e}"); std::process::exit(1) });
            let ctx = a.get(6).and_then(|p| std::fs::read_to_string(p).ok()).unwrap_or_default();
            if !ctx.trim().is_empty() {
                t.set_context(&[(ctx.as_str(), 1.3)], 0.0);
            }
            let out = std::io::stdout();
            let mut out = out.lock();
            let emit = |out: &mut std::io::StdoutLock, ws: Vec<tinyasr::Word>| {
                let items: Vec<String> = ws.iter().map(|w| format!(
                    "{{\"text\":\"{}\",\"start\":{:.3},\"end\":{:.3},\"join\":{}}}", esc(&w.text), w.start, w.end, w.join)).collect();
                writeln!(out, "[{}]", items.join(",")).unwrap();
                out.flush().unwrap();
            };
            let mut f = std::fs::File::open(&a[4]).expect("audio file");
            let mut buf = vec![0u8; 16_000 * 4 * 30];
            let mut pcm: Vec<f32> = Vec::new();
            let mut carry: Vec<u8> = Vec::new();
            loop {
                let n = f.read(&mut buf).expect("read audio");
                if n == 0 { break; }
                carry.extend_from_slice(&buf[..n]);
                let whole = carry.len() / 4 * 4;
                pcm.clear();
                pcm.extend(carry[..whole].chunks_exact(4).map(|b| f32::from_le_bytes([b[0], b[1], b[2], b[3]])));
                carry.drain(..whole);
                t.push(&pcm);
                while let Some(ws) = t.next() { emit(&mut out, ws); }
                eprintln!("pos {:.0}s", t.position());
            }
            t.finish();
            while let Some(ws) = t.next() { emit(&mut out, ws); }
        }
        _ => { eprintln!("unknown command"); std::process::exit(2); }
    }
}
