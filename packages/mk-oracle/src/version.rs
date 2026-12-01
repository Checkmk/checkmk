// Copyright (C) 2025 Checkmk GmbH
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.
//
// SPDX-License-Identifier: Apache-2.0

// Bazel replaces this file entirely via file_from_flag.
// Cargo uses this as-is: CMK_VERSION env overrides the fallback at compile time.
pub const VERSION: &str = match option_env!("CMK_VERSION") {
    Some(v) => v,
    None => "3.0.0-beta.1",
};
