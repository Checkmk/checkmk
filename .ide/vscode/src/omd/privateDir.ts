/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import * as fs from 'fs'
import * as os from 'os'
import * as path from 'path'
import * as vscode from 'vscode'

import { error } from '../core/log'

function currentUid(): number {
  return process.getuid?.() ?? -1
}

function isPrivateDir(dir: string, uid: number): boolean {
  try {
    const stat = fs.lstatSync(dir)
    return stat.isDirectory() && stat.uid === uid && (stat.mode & 0o077) === 0
  } catch {
    return false
  }
}

/** XDG_RUNTIME_DIR if it is a directory that only the user can enter, as it should be */
function runtimeDir(): string | undefined {
  const dir = process.env.XDG_RUNTIME_DIR
  if (!dir || !path.isAbsolute(dir)) return undefined
  const resolved = path.resolve(dir)
  return isPrivateDir(resolved, currentUid()) ? resolved : undefined
}

/**
 * A directory of the user's own for the files of the sudo commands: in XDG_RUNTIME_DIR, which other
 * users cannot enter, or else in the temp directory, where they could create it first.
 */
export function privateDirPath(name: string): string {
  return path.join(runtimeDir() ?? path.resolve(os.tmpdir()), `${name}-${currentUid()}`)
}

/**
 * Why other users could rename the directory away and put one of theirs in its place: as owners of
 * its parent, also of a symbolic link to it, or as long as they can write to a parent that isn't
 * sticky. The directories above are taken to be safe, as those of the temp directory and of
 * XDG_RUNTIME_DIR are.
 */
function replaceable(dir: string, uid: number): string | undefined {
  const parent = path.dirname(dir)
  const [link, target] = [fs.lstatSync(parent), fs.statSync(parent)]
  if ([link, target].some((stat) => stat.uid !== uid && stat.uid !== 0)) {
    return `${parent} belongs to another user`
  }
  if ((target.mode & 0o022) !== 0 && (target.mode & 0o1000) === 0) {
    return `${parent} lets other users replace ${dir}`
  }
  return undefined
}

function problemWith(dir: string, uid: number): string | undefined {
  const replaceableBy = replaceable(dir, uid)
  if (replaceableBy !== undefined) return replaceableBy
  try {
    fs.mkdirSync(dir, { mode: 0o700 })
  } catch (err) {
    if ((err as NodeJS.ErrnoException).code !== 'EEXIST') return (err as Error).message
  }
  const stat = fs.lstatSync(dir)
  if (stat.isSymbolicLink()) return `${dir} is a symbolic link`
  if (!stat.isDirectory()) return `${dir} is not a directory`
  if (stat.uid !== uid) return `${dir} belongs to another user`
  if ((stat.mode & 0o077) !== 0) return `${dir} is open to other users`
  return undefined
}

/**
 * Creates the directory if needed, and throws unless it is a directory of the user's own that
 * others can neither enter nor replace. Otherwise another user could see what the sudo commands
 * print, or plant symlinks that redirect what the user writes there.
 */
export function ensurePrivateDir(dir: string, uid = currentUid()): void {
  let problem: string | undefined
  try {
    problem = problemWith(dir, uid)
  } catch (err) {
    problem = (err as Error).message
  }
  if (problem === undefined) return
  const remedy = dir.startsWith(`${runtimeDir()}${path.sep}`)
    ? 'Have it removed.'
    : 'Have it removed, or start VS Code with TMPDIR set to a directory of your own.'
  throw new Error(`${problem}, but CMK needs a directory there that only you can use. ${remedy}`)
}

// The last problem reported for each directory
const _reported = new Map<string, string>()

/** Why ensurePrivateDir refuses the directory, if it does. It says so in the log and in a
 *  notification, once for each problem in a row. */
export function privateDirProblem(dir: string): string | undefined {
  try {
    ensurePrivateDir(dir)
    _reported.delete(dir)
    return undefined
  } catch (err) {
    const problem = (err as Error).message
    if (_reported.get(dir) !== problem) {
      _reported.set(dir, problem)
      error(`CMK: ${problem}`)
      void vscode.window.showErrorMessage(`CMK: ${problem}`)
    }
    return problem
  }
}

/** Whether ensurePrivateDir accepts the directory, see privateDirProblem. */
export function usablePrivateDir(dir: string): boolean {
  return privateDirProblem(dir) === undefined
}
