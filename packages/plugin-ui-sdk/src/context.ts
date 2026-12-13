import type { Component, InjectionKey } from 'vue'
import type { FrameClient, JsonObject } from './client.js'

export interface PanelContext {
  client: FrameClient
  extensions: Readonly<Record<string, Component>>
  overlay(): HTMLElement | null
  run(action: string, args: JsonObject): Promise<unknown>
  error(error: unknown): void
}

export const panelKey: InjectionKey<PanelContext> = Symbol('OhMyMeme plugin panel')
