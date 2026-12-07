/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
/**
 * Reading and writing map configuration.
 *
 * A map is a Checkmk visual, so its CRUD is the GUI's: the internal REST API
 * applies the pagetype permission model (own / foreign / built-in) by name, and
 * the calls ride the GUI session like every other page. The daemon owns only
 * live state and never stores a map.
 */
import type { components } from 'cmk-shared-typing/typescript/openapi_internal'
import client, { unwrap } from 'cmk-ui-library/lib/rest-api-client/client'

import { uploadedFile } from '@/maps/api/upload'
import { accessFromWire, mapListObjectToRead, mapRequestBody } from '@/maps/api/wire'
import type { CfgImport, MapAccess, MapConfig, MapEnvelope, MapRead } from '@/maps/types/api'
import { withViewDefaults } from '@/maps/utils/model'

/** The bytes the GUI signed, which the daemon verifies verbatim. */
export interface SignedBytes {
  config_b64: string
  sig: string
}

/**
 * What a save stored: the viewer's access to the map, its signed bytes, the ETag
 * the next save of it sends and the name of its background, which the server
 * chooses.
 */
export interface SavedMap {
  access: MapAccess
  signed: SignedBytes
  etag: string
  backgroundImage: string | null
}

/**
 * A map as the daemon must receive it: the exact bytes the GUI signed, so a
 * viewer cannot substitute a tampered config for a foreign map, plus those bytes
 * parsed for rendering. ``config`` is never re-serialised back into a request.
 */
export interface SignedMap extends SignedBytes {
  config: MapConfig
  access: MapAccess
  /**
   * Titles of the maps this map links to, keyed by map id, resolved by the GUI
   * against the viewer's permissions. It travels beside the signed bytes, never
   * inside them: the signature covers the stored config.
   */
  map_link_titles: Record<string, string>
  /** What a save of this version sends, so it is refused once another landed. */
  etag: string
}

type RawSignedMap = components['schemas']['MapsSignedMapResponse']

/**
 * Decodes a base64url (unpadded, ``-``/``_``) payload to a UTF-8 string. Map
 * aliases and labels may be non-ASCII, so this goes through bytes.
 */
function b64urlToString(b64url: string): string {
  const b64 = b64url.replace(/-/g, '+').replace(/_/g, '/')
  const padded = b64.padEnd(Math.ceil(b64.length / 4) * 4, '=')
  const bin = atob(padded)
  return new TextDecoder().decode(Uint8Array.from(bin, (c) => c.charCodeAt(0)))
}

function decodeSignedMap(raw: RawSignedMap, etag: string): SignedMap {
  const stored = JSON.parse(b64urlToString(raw.config_b64)) as MapConfig
  return {
    // A stored view leaves out what holds its default, as the API does.
    config: { ...stored, view: withViewDefaults(stored.view) },
    config_b64: raw.config_b64,
    sig: raw.sig,
    access: accessFromWire(raw),
    map_link_titles: raw.map_link_titles,
    etag
  }
}

// Both endpoints declare an ETag, so a response without one leaves nothing to save against.
function requireEtag(response: Response): string {
  const etag = response.headers.get('ETag')
  if (etag === null) {
    throw new Error('The response carries no ETag')
  }
  return etag
}

export class MapConfigApi {
  /** Creates a map owned by the session user. Visibility is clamped server-side. */
  public async create(map: MapConfig, envelope?: MapEnvelope): Promise<void> {
    unwrap(
      await client.POST('/domain-types/map/collections/all', {
        params: { header: { 'Content-Type': 'application/json' } },
        body: mapRequestBody(map, envelope)
      })
    )
  }

  /**
   * Updates a map in place.
   *
   * The server resolves it by name and applies the permission model — an own map
   * is updated, a foreign one edited in place, a built-in customized into an own
   * override — so no owner travels with the request. Omitting the envelope
   * preserves the stored sharing scope and Monitor menu choice, which is what a
   * routine autosave wants.
   * ``ifMatch`` is the ETag of the version the edit was made on, refused with 412
   * once another save landed; ``*`` stores it regardless.
   */
  public async update(
    map: MapConfig,
    envelope: MapEnvelope | undefined,
    ifMatch: string
  ): Promise<SavedMap> {
    const result = await client.PUT('/objects/map/{name}', {
      params: {
        path: { name: map.name },
        header: { 'If-Match': ifMatch, 'Content-Type': 'application/json' }
      },
      body: mapRequestBody(map, envelope)
    })
    const saved = unwrap(result)
    // What was stored, not what was asked for: the server narrows the sharing
    // scope to what the user may publish, and saving a built-in makes it own.
    return {
      access: accessFromWire(saved.extensions),
      signed: { config_b64: saved.extensions.config_b64, sig: saved.extensions.sig },
      etag: requireEtag(result.response),
      backgroundImage: saved.extensions.config.background_image ?? null
    }
  }

  public async list(): Promise<MapRead[]> {
    const collection = unwrap(await client.GET('/domain-types/map/collections/all'))
    return collection.value.map(mapListObjectToRead)
  }

  /**
   * The map as the SPA opens it: only the signed bytes, which the daemon verifies
   * verbatim, and the viewer's access to it.
   */
  public async get(name: string): Promise<SignedMap> {
    const result = await client.GET('/objects/maps_signed_map/{name}', {
      params: { path: { name } }
    })
    return decodeSignedMap(unwrap(result), requireEtag(result.response))
  }

  /** Deletes a map. Built-ins are refused and a foreign map needs the permission. */
  public async delete(name: string): Promise<void> {
    unwrap(
      await client.DELETE('/objects/map/{name}', {
        params: { path: { name }, header: { 'If-Match': '*' } }
      })
    )
  }

  /**
   * Uploads a map background. Only the file is stored here; the map's
   * ``background_image`` field is persisted by the map save, so the caller adopts
   * the returned (capability-carrying) filename.
   */
  public async uploadBackground(mapName: string, file: File): Promise<{ filename: string }> {
    return unwrap(
      await client.POST('/objects/map/{name}/actions/upload-background/invoke', {
        params: { path: { name: mapName }, header: { 'Content-Type': 'application/json' } },
        body: await uploadedFile(file)
      })
    )
  }

  public async deleteBackground(mapName: string): Promise<void> {
    unwrap(
      await client.POST('/objects/map/{name}/actions/delete-background/invoke', {
        params: { path: { name: mapName } }
      })
    )
  }

  /**
   * Parses a NagVis ``.cfg`` into a map without storing it — the format knowledge
   * is the GUI's. The result is a draft the editor shows before the user saves,
   * plus the connection remaps the importer had to guess.
   */
  public async parseCfg(file: File): Promise<CfgImport> {
    const { filename, content } = await uploadedFile(file)
    const parsed = unwrap(
      await client.POST('/domain-types/map/actions/parse-cfg/invoke', {
        params: { header: { 'Content-Type': 'application/json' } },
        body: { filename, content }
      })
    )
    // The draft is the map document itself, which the REST layer carries opaquely:
    // a map's shape is validated by the daemon, the GUI only stores and forwards
    // it. It is the same shape the editor works in.
    return { map: parsed.map as unknown as MapConfig, warnings: parsed.warnings }
  }
}
