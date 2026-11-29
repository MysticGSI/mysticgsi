//! File adapter for puffdiff's bit-exact Android PUF1 decoder.
use std::{env, fs, process};

fn run() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<_> = env::args_os().skip(1).collect();
    if args.len() != 4 {
        return Err("usage: mystic-puffpatch SOURCE PATCH OUTPUT EXPECTED_SIZE".into());
    }
    let expected: usize = args[3].to_str().ok_or("invalid size")?.parse()?;
    let source = fs::read(&args[0])?;
    let patch = fs::read(&args[1])?;
    let output = puffdiff::puffpatch(&source, &patch)?;
    if output.len() != expected {
        return Err(format!("PUFFDIFF output size {} != {}", output.len(), expected).into());
    }
    fs::write(&args[2], output)?;
    Ok(())
}

fn main() {
    if let Err(error) = run() {
        eprintln!("{error}");
        process::exit(1);
    }
}
