/**
 * Shared persona media adapters (plan 253).
 *
 * The contract carries either a portable data URL or a server-mediated
 * content-addressed asset (`asset_id`/`url`). The headless library helpers
 * validate same-origin media paths and reject remote origins; this module
 * keeps the app's API snake_case shapes and library camelCase shapes in sync
 * and normalizes the `/thumb` variant returned by list/bootstrap endpoints.
 */
import {
  personaAvatarFromContract,
  personaAvatarToContract,
  personaMediaPath,
  personaTagImageFromContract,
  personaTagImageToContract,
  safePersonaDataUrl,
  safePersonaMediaUrl,
} from '@neuronection/assistant-ui/persona-fields';

import type {
  PersonaAvatar,
  PersonaTag as ApiPersonaTag,
  PersonaTagInput,
} from '../api/personas';

export interface PersonaAvatarAssetRef {
  asset_id: string;
  url: string;
  thumb_url?: string;
}

export interface PersonaAvatarDisplayFields {
  avatarUrl?: string;
  avatarAssetId?: string;
  avatarThumbUrl?: string;
}

export interface LibraryPersonaTag {
  label: string;
  icon?: string;
  imageUrl?: string;
  assetId?: string;
  url?: string;
  thumbUrl?: string;
}

/**
 * Contract avatar -> editable draft fields. `avatar` stays the portable
 * data URL (compatibility with export/import and existing rows) and
 * `avatar_asset` carries the server asset reference when present.
 */
export function avatarDraftFieldsFromContract(
  avatar: PersonaAvatar | null | undefined,
): { avatar: string | null; avatar_asset: PersonaAvatarAssetRef | null } {
  const value = personaAvatarFromContract(avatar ?? null);
  if (!value) return { avatar: null, avatar_asset: null };
  if (typeof value === 'string') {
    const dataUrl = safePersonaDataUrl(value) ?? null;
    return { avatar: dataUrl, avatar_asset: null };
  }
  const dataUrl = value.data_url ? safePersonaDataUrl(value.data_url) ?? null : null;
  const assetId = value.asset_id;
  if (!assetId) {
    return { avatar: dataUrl, avatar_asset: null };
  }
  const rawUrl = safePersonaMediaUrl(avatar?.url);
  const rawWasThumb = Boolean(rawUrl?.endsWith('/thumb'));
  const fullUrl =
    (rawWasThumb ? undefined : rawUrl) ??
    safePersonaMediaUrl(value.url) ??
    personaMediaPath(assetId);
  if (!fullUrl) {
    return { avatar: dataUrl, avatar_asset: null };
  }
  const thumb =
    (rawWasThumb ? rawUrl : undefined) ??
    (value.thumb_url ? safePersonaMediaUrl(value.thumb_url) : undefined);
  return {
    avatar: dataUrl,
    avatar_asset: {
      asset_id: assetId,
      url: fullUrl,
      ...(thumb ? { thumb_url: thumb } : {}),
    },
  };
}

/** Draft avatar fields -> wire contract (asset ref wins over data URL). */
export function avatarContractFromDraft(
  avatar: string | null,
  asset: PersonaAvatarAssetRef | null,
): PersonaAvatar | null {
  if (asset?.asset_id) {
    const contract = personaAvatarToContract({
      asset_id: asset.asset_id,
      url: asset.url,
      ...(asset.thumb_url ? { thumb_url: asset.thumb_url } : {}),
      ...(avatar ? { data_url: avatar } : {}),
    });
    if (contract?.asset_id) return contract;
  }
  if (!avatar) return null;
  const contract = personaAvatarToContract(avatar);
  return contract && (contract.asset_id || contract.data_url) ? contract : null;
}

/**
 * Contract avatar -> card/switcher render fields. Lists get a thumb variant;
 * remote URLs are rejected by the library helpers and never reach `<img>`.
 */
export function avatarDisplayFields(
  avatar: PersonaAvatar | null | undefined,
): PersonaAvatarDisplayFields {
  const value = personaAvatarFromContract(avatar ?? null);
  if (!value) return {};
  if (typeof value === 'string') {
    return { avatarUrl: value };
  }
  const assetId = value.asset_id;
  const rawUrl = safePersonaMediaUrl(avatar?.url);
  const rawWasThumb = Boolean(rawUrl?.endsWith('/thumb'));
  const dataUrl = value.data_url ? safePersonaDataUrl(value.data_url) : undefined;
  if (!assetId) {
    const src = dataUrl ?? safePersonaImageUrlOrUndefined(rawUrl);
    return src ? { avatarUrl: src } : {};
  }
  const fullUrl =
    (rawWasThumb ? undefined : rawUrl) ??
    safePersonaMediaUrl(value.url) ??
    personaMediaPath(assetId);
  const thumb =
    (rawWasThumb ? rawUrl : undefined) ??
    (value.thumb_url ? safePersonaMediaUrl(value.thumb_url) : undefined) ??
    personaMediaPath(assetId, true);
  return {
    ...(dataUrl ? { avatarUrl: dataUrl } : fullUrl ? { avatarUrl: fullUrl } : {}),
    avatarAssetId: assetId,
    ...(thumb ? { avatarThumbUrl: thumb } : {}),
  };
}

function safePersonaImageUrlOrUndefined(url?: string | null): string | undefined {
  if (!url) return undefined;
  if (url.startsWith('data:image/')) return safePersonaDataUrl(url);
  return safePersonaMediaUrl(url);
}

/** API snake_case tag -> editable draft input with asset/data URL refs. */
export function tagInputFromContract(tag: ApiPersonaTag): PersonaTagInput {
  const media = personaTagImageFromContract({
    image_url: tag.image_url ?? undefined,
    asset_id: tag.asset_id ?? undefined,
    url: tag.url ?? undefined,
  });
  const base: PersonaTagInput = {
    label: tag.label,
    ...(tag.icon ? { icon: tag.icon } : {}),
  };
  if (typeof media === 'string') {
    return { ...base, image_url: media };
  }
  if (media && typeof media === 'object') {
    const mediaWithData = media as {
      asset_id?: string;
      url?: string;
      thumb_url?: string;
    };
    const assetId = mediaWithData.asset_id;
    if (assetId) {
      const rawUrl = mediaWithData.url;
      const fullUrl = rawUrl?.endsWith('/thumb')
        ? personaMediaPath(assetId)
        : rawUrl ?? personaMediaPath(assetId);
      return {
        ...base,
        asset_id: assetId,
        url: fullUrl ?? undefined,
      };
    }
    if (mediaWithData.url) {
      return { ...base, url: mediaWithData.url };
    }
  }
  return base;
}

/** API tag -> library tag (chips/cards resolve the thumb path safely). */
export function toLibraryTag(tag: PersonaTagInput | ApiPersonaTag): LibraryPersonaTag {
  const media = personaTagImageFromContract({
    image_url: tag.image_url ?? undefined,
    asset_id: tag.asset_id ?? undefined,
    url: tag.url ?? undefined,
  });
  const base: LibraryPersonaTag = {
    label: tag.label,
    ...(tag.icon ? { icon: tag.icon } : {}),
  };
  if (typeof media === 'string') {
    return { ...base, imageUrl: media };
  }
  if (!media || typeof media !== 'object') return base;
  const assetId = media.asset_id;
  if (!assetId) {
    return media.data_url ? { ...base, imageUrl: media.data_url } : base;
  }
  const rawUrl = safePersonaMediaUrl(tag.url);
  const rawWasThumb = Boolean(rawUrl?.endsWith('/thumb'));
  const fullUrl =
    (rawWasThumb ? undefined : rawUrl) ??
    safePersonaMediaUrl(media.url) ??
    personaMediaPath(assetId);
  const thumbUrl =
    (rawWasThumb ? rawUrl : undefined) ??
    (media.thumb_url ? safePersonaMediaUrl(media.thumb_url) : undefined) ??
    personaMediaPath(assetId, true);
  return {
    ...base,
    assetId,
    ...(fullUrl ? { url: fullUrl } : {}),
    ...(thumbUrl ? { thumbUrl } : {}),
  };
}

/** Library tag -> API snake_case input (asset refs preferred over data URL). */
export function fromLibraryTag(tag: LibraryPersonaTag): PersonaTagInput {
  const media = personaTagImageToContract({
    imageUrl: tag.imageUrl,
    assetId: tag.assetId,
    url: tag.url,
    thumbUrl: tag.thumbUrl,
  });
  return {
    label: tag.label,
    ...(tag.icon ? { icon: tag.icon } : {}),
    ...(media ?? {}),
  };
}
