//! Stdio tool server entry point.

use std::io::Write as _;

fn main() -> std::io::Result<()> {
    let admitted = toolcore::admit(3).unwrap_or(0);
    writeln!(std::io::stdout().lock(), "admitted {admitted}")
}
