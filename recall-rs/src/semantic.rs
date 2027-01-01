// The one memory closest in meaning, for question-shaped prompts only. The
// embedding comes from anamnesisd over its private socket; see engine/recall.py
// for how the gate was chosen.
use crate::{env_f64, env_or, Fallback, File, Res};
use rusqlite::{Connection, OpenFlags};
use serde::Deserialize;
use socket2::{Domain, SockAddr, Socket, Type};
use std::collections::{HashMap, HashSet};
use std::io::{Read, Write};
use std::os::fd::{AsRawFd, OwnedFd};
use std::os::unix::fs::MetadataExt;
use std::os::unix::net::UnixStream;
use std::path::Path;
use std::time::Duration;
use std::{fs, mem};

const SEM_FLOOR: f64 = 0.55;
const PROTO: u32 = 1;
const MAX_REQ: usize = 8192;
// "what's" and the like need no entry: the apostrophe already ends the word "what"
const QUESTION: &str = "what who whom where when why how which is am are was were do does did \
can could has have had whats";

fn is_question(prompt: &str) -> bool {
    let low = prompt.to_lowercase();
    let first = low.split(|c: char| !c.is_alphanumeric() && c != '_').next().unwrap_or("");
    prompt.contains('?') || QUESTION.split_whitespace().any(|w| w == first)
}

pub fn hit(prompt: &str, files: &[File], skip: &HashSet<String>, db: &str) -> Res<Option<usize>> {
    if env_or("ANAMNESIS_RECALL_SEMANTIC", "1") == "0" || !is_question(prompt) || !Path::new(db).exists() {
        return Ok(None);
    }
    match env_or("ANAMNESIS_EMBED_BACKEND", "ollama").trim().to_lowercase().as_str() {
        "none" => Ok(None),
        // a broken semantic step must not cost the keyword hits
        "fastembed" => Ok(closest(prompt, files, skip, db).unwrap_or(None)),
        _ => Err(Fallback), // Ollama speaks HTTP: Python's job
    }
}

fn closest(prompt: &str, files: &[File], skip: &HashSet<String>, db: &str) -> Res<Option<usize>> {
    let model = env_or("ANAMNESIS_FASTEMBED_MODEL", "nomic-ai/nomic-embed-text-v1.5");
    let fp = format!("fastembed:{model}");
    let v = query_vec(prompt, &fp)?;
    let con = Connection::open_with_flags(db, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    let has_meta = con.prepare("SELECT 1 FROM sqlite_master WHERE name='meta'")?.exists([])?;
    if has_meta {
        let mut st = con.prepare("SELECT value FROM meta WHERE key='fingerprint'")?;
        let mut rows = st.query([])?;
        if let Some(r) = rows.next()? {
            if r.get::<_, String>(0)? != fp {
                return Ok(None); // index from another model: the numbers would be noise
            }
        }
    }
    let by_path: HashMap<&str, usize> = files.iter().enumerate().map(|(i, f)| (f.path.as_str(), i)).collect();
    let vn = norm(v.iter().copied());
    let mut best: Option<(f64, usize)> = None;
    let mut st = con.prepare("SELECT path, embedding FROM mem")?;
    let mut rows = st.query([])?;
    while let Some(r) = rows.next()? {
        let Some(&i) = by_path.get(r.get_ref(0)?.as_str()?) else { continue };
        if !files[i].e.active || skip.contains(&files[i].stem) {
            continue;
        }
        let blob = r.get_ref(1)?.as_blob()?;
        if blob.len() != v.len() * 4 {
            return Ok(None);
        }
        let m = blob.chunks_exact(4).map(|b| f32::from_le_bytes([b[0], b[1], b[2], b[3]]) as f64);
        let dot: f64 = m.clone().zip(&v).map(|(a, b)| a * b).sum();
        let sim = dot / (norm(m) * vn + 1e-9);
        if best.is_none_or(|(s, _)| sim > s) {
            best = Some((sim, i));
        }
    }
    let floor = env_f64("ANAMNESIS_RECALL_SEM_FLOOR", SEM_FLOOR);
    Ok(best.filter(|b| b.0 >= floor).map(|b| b.1))
}

fn norm(v: impl Iterator<Item = f64>) -> f64 {
    v.map(|x| x * x).sum::<f64>().sqrt()
}

#[derive(Deserialize)]
struct Reply {
    v: u32,
    fp: String,
    vec: Vec<f64>,
}

fn query_vec(text: &str, fp: &str) -> Res<Vec<f64>> {
    let uid = unsafe { libc::getuid() };
    let base = match env_or("XDG_RUNTIME_DIR", "") {
        s if s.is_empty() => format!("/tmp/anamnesis-{uid}"),
        s => s,
    };
    let dir = format!("{base}/anamnesis");
    for d in [&base, &dir] {
        let st = fs::symlink_metadata(d)?;
        // a dir someone else owns or can enter could hold a planted socket
        if !st.is_dir() || st.uid() != uid || st.mode() & 0o077 != 0 {
            return Err(Fallback);
        }
    }
    // non-blocking: connect() to a stuck helper with a full queue would wait without limit
    let sock = Socket::new(Domain::UNIX, Type::STREAM, None)?;
    sock.set_nonblocking(true)?;
    sock.connect(&SockAddr::unix(format!("{dir}/embed.sock"))?)?;
    sock.set_nonblocking(false)?;
    let mut s = UnixStream::from(OwnedFd::from(sock));
    if peer_uid(&s)? != uid {
        return Err(Fallback);
    }
    let t = Duration::try_from_secs_f64(env_f64("ANAMNESIS_RECALL_SEM_TIMEOUT", 0.25))?;
    s.set_read_timeout(Some(t))?;
    s.set_write_timeout(Some(t))?;
    s.write_all(request(text)?.as_bytes())?;
    let mut buf = Vec::new();
    let mut chunk = [0u8; 65536];
    while buf.last() != Some(&b'\n') {
        match s.read(&mut chunk)? {
            0 => break,
            n => buf.extend_from_slice(&chunk[..n]),
        }
    }
    let r: Reply = serde_json::from_slice(&buf)?;
    if r.v != PROTO || r.fp != fp {
        return Err(Fallback);
    }
    Ok(r.vec)
}

/// Cuts the text, never the encoded JSON: a cut inside a string is invalid JSON.
fn request(text: &str) -> Res<String> {
    let mut chars: Vec<char> = text.chars().collect();
    loop {
        let t: String = chars.iter().collect();
        let req = format!("{{\"v\": {PROTO}, \"text\": {}}}", serde_json::to_string(&t)?);
        if req.len() < MAX_REQ {
            return Ok(req + "\n");
        }
        chars.truncate(chars.len() * 3 / 4);
    }
}

fn peer_uid(s: &UnixStream) -> Res<u32> {
    let mut c: libc::ucred = unsafe { mem::zeroed() };
    let mut len = mem::size_of::<libc::ucred>() as libc::socklen_t;
    let rc = unsafe {
        libc::getsockopt(s.as_raw_fd(), libc::SOL_SOCKET, libc::SO_PEERCRED, (&raw mut c).cast(), &mut len)
    };
    if rc == 0 { Ok(c.uid) } else { Err(Fallback) }
}
