// Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
// This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
// conditions defined in the file COPYING, which is part of this source code package.

use anyhow::{bail, Result as AnyhowResult};
use std::fs::{File, TryLockError};
use std::num::NonZeroU32;
use std::path::Path;
use std::time::Duration;

/// Held by a writer from before it loads until after it saves, so that no
/// other writer changes the file in between. Only [`WriteLock::acquire`]
/// makes one.
pub struct WriteLock {
    _file: File,
}

impl WriteLock {
    /// Lock `path`, created if missing, in up to `attempts` tries `retry_delay`
    /// apart.
    pub fn acquire(path: &Path, attempts: NonZeroU32, retry_delay: Duration) -> AnyhowResult<Self> {
        let file = File::options()
            .create(true)
            .write(true)
            .truncate(false)
            .open(path)?;

        for attempt in 1..=attempts.get() {
            match file.try_lock() {
                Ok(()) => return Ok(Self { _file: file }),
                Err(TryLockError::WouldBlock) => {
                    if attempt < attempts.get() {
                        if attempt == 1 {
                            log::warn!("Waiting for {path:?}, another process holds it");
                        }
                        std::thread::sleep(retry_delay);
                    }
                }
                Err(TryLockError::Error(e)) => return Err(e.into()),
            }
        }
        bail!("Could not lock {path:?} after {attempts} attempts")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_acquire_gives_up_while_another_handle_holds_it() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("write.lock");
        let held = File::create(&path).unwrap();
        held.lock().unwrap();

        assert!(WriteLock::acquire(&path, NonZeroU32::new(3).unwrap(), Duration::ZERO).is_err());
    }

    #[test]
    fn test_acquire_takes_it_once_released_between_attempts() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("write.lock");
        let held = File::create(&path).unwrap();
        held.lock().unwrap();

        let releasing = std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(10));
            drop(held);
        });

        assert!(WriteLock::acquire(
            &path,
            NonZeroU32::new(3).unwrap(),
            Duration::from_millis(50)
        )
        .is_ok());
        releasing.join().unwrap();
    }
}
