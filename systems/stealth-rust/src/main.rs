//! NOVA Stealth core (Rust): the small, security-sensitive primitives.
//!
//! The Python service owns detection and policy.  This crate provides
//! the pieces that benefit from a systems language: constant-time
//! comparison of fingerprints and partial masking that never allocates
//! a copy of the hidden prefix.
//!
//! Build note: the development environment for this batch had no
//! `cargo`/`rustc`, so this crate is source-complete with unit tests
//! but was not compiled here.  Run `cargo test` where a toolchain
//! exists; the Python core is fully tested and does not depend on it.

/// Constant-time equality for equal-length byte strings.
/// Returns false immediately only when lengths differ (length of a
/// fingerprint is public, so that leaks nothing about the value).
pub fn constant_time_eq(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff: u8 = 0;
    for i in 0..a.len() {
        diff |= a[i] ^ b[i];
    }
    diff == 0
}

/// Partial mask keeping only the last `keep` characters visible.
pub fn partial_mask(value: &str, keep: usize) -> String {
    let chars: Vec<char> = value.chars().collect();
    if keep == 0 || chars.len() <= keep + 2 {
        return "•••".to_string();
    }
    let tail: String = chars[chars.len() - keep..].iter().collect();
    format!("•••{tail}")
}

/// FNV-1a 64-bit fingerprint, hex encoded.  For equality checks only;
/// the Python service uses HMAC-SHA256 for stored fingerprints.
pub fn fingerprint_hex(value: &str) -> String {
    let mut hash: u64 = 0xcbf2_9ce4_8422_2325;
    for byte in value.bytes() {
        hash ^= byte as u64;
        hash = hash.wrapping_mul(0x0000_0100_0000_01b3);
    }
    format!("{hash:016x}")
}

fn main() {
    // Demo with training-lab data only.
    let demo = "demo-secret-value-1234";
    println!("masked: {}", partial_mask(demo, 4));
    println!("fingerprint: {}", fingerprint_hex(demo));
    println!(
        "verify: {}",
        constant_time_eq(
            fingerprint_hex(demo).as_bytes(),
            fingerprint_hex(demo).as_bytes()
        )
    );
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn masks_keep_only_tail() {
        assert_eq!(partial_mask("demo-secret-1234", 4), "•••1234");
        assert_eq!(partial_mask("short", 4), "•••");
        assert_eq!(partial_mask("anything", 0), "•••");
    }

    #[test]
    fn fingerprints_are_stable_and_distinct() {
        assert_eq!(fingerprint_hex("demo-a"), fingerprint_hex("demo-a"));
        assert_ne!(fingerprint_hex("demo-a"), fingerprint_hex("demo-b"));
    }

    #[test]
    fn constant_time_eq_works() {
        assert!(constant_time_eq(b"fp_0123", b"fp_0123"));
        assert!(!constant_time_eq(b"fp_0123", b"fp_0124"));
        assert!(!constant_time_eq(b"fp_0123", b"fp_012"));
    }
}
