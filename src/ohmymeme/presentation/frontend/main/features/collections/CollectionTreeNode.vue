<script setup lang="ts">
import { ref, computed } from 'vue'
import { NButton } from 'naive-ui'
import { ChevronRight, Ellipsis, Inbox, Folder, FolderInput, FolderPlus } from '@lucide/vue'
import type { Collection } from '../../shared/types'

const props = defineProps<{
  node: Collection
  activeId: number | null
  dropId?: number | null
  copyDrop?: boolean
  depth: number
}>()

const emit = defineEmits<{
  select: [id: number]
  'folder-context': [e: MouseEvent, id: number, name: string]
}>()

const expanded = ref(props.depth < 2)
const hasChildren = computed(() => !!(props.node.children && props.node.children.length > 0))

function toggleExpand(e: Event) {
  e.stopPropagation()
  expanded.value = !expanded.value
}

function onChildContext(e: MouseEvent, id: number, name: string) {
  emit('folder-context', e, id, name)
}

function onMoreClick(e: MouseEvent) {
  emit('folder-context', e, props.node.id, props.node.name)
}
</script>

<template>
  <div class="tree-node">
    <div
      class="tree-row"
      :data-collection-id="node.id > 0 ? node.id : undefined"
      :class="{ active: activeId === node.id, 'drop-target': dropId === node.id }"
      :style="{ paddingInlineStart: (3 + Math.min(depth, 5) * 11) + 'px' }"
      role="treeitem"
      tabindex="0"
      :aria-selected="activeId === node.id"
      @click="emit('select', node.id)"
      @contextmenu="emit('folder-context', $event, node.id, node.name)"
      @keydown.enter.self.prevent="emit('select', node.id)"
      @keydown.space.self.prevent="emit('select', node.id)"
    >
      <span
        v-if="hasChildren"
        class="tree-toggle"
        :class="{ expanded }"
        role="button"
        tabindex="0"
        :aria-expanded="expanded"
        :aria-label="expanded ? '收起子分组' : '展开子分组'"
        @click="toggleExpand"
        @keydown.enter.prevent="toggleExpand"
        @keydown.space.prevent="toggleExpand"
      ><ChevronRight :size="12" /></span>
      <span v-else class="tree-toggle-space" aria-hidden="true"></span>
      <span class="tree-icon">
        <Inbox v-if="node.id === -4" :size="16" :stroke-width="1.75" />
        <component v-else-if="dropId === node.id" :is="copyDrop ? FolderPlus : FolderInput" :size="16" aria-hidden="true" />
        <Folder v-else :size="16" :stroke-width="1.75" />
      </span>
      <span class="tree-label" :title="node.name">{{ node.name }}</span>
      <span class="tree-count">{{ node.count || 0 }}</span>
      <NButton
        class="tree-more"
        quaternary
        size="tiny"
        aria-label="分组操作"
        @click.stop="onMoreClick"
      ><Ellipsis :size="14" /></NButton>
    </div>

    <div v-if="hasChildren && expanded" class="tree-children">
      <CollectionTreeNode
        v-for="child in node.children"
        :key="child.id"
        :node="child"
        :active-id="activeId"
        :drop-id="dropId ?? null"
        :copy-drop="copyDrop ?? false"
        :depth="depth + 1"
        @select="emit('select', $event)"
        @folder-context="onChildContext"
      />
    </div>
  </div>
</template>

<style scoped>
.tree-node {
  margin-bottom: 1px;
}

.tree-row {
  display: flex;
  align-items: center;
  gap: 5px;
  padding: 5px 3px;
  border-radius: var(--radius-sm);
  cursor: pointer;
  transition: background 0.1s;
  min-width: 0;
}

.tree-row:hover {
  background: var(--gray-3);
}

.tree-row.active {
  background: var(--blue-5);
  color: var(--blue-11);
}

.tree-row.drop-target {
  background: var(--blue-5);
  color: var(--blue-12);
  box-shadow: inset 0 0 0 2px var(--blue-9);
}

.tree-toggle,
.tree-toggle-space {
  flex: 0 0 12px;
}

.tree-toggle {
  height: 14px;
  font-size: 9px;
  color: var(--gray-11);
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  transition: transform 0.15s ease;
  user-select: none;
}

.tree-toggle.expanded {
  transform: rotate(90deg);
}

.tree-icon {
  font-size: 13px;
  flex-shrink: 0;
}

.tree-more {
  width: 22px;
  height: 22px;
  padding: 0;
  flex-shrink: 0;
  opacity: 0;
  transition: opacity 0.1s;
}

.tree-row:hover .tree-more,
.tree-more:focus-visible {
  opacity: 1;
}

.tree-label {
  flex: 1;
  font-size: 13px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  min-width: 0;
}

.tree-count {
  font-size: 11px;
  color: var(--gray-11);
  flex-shrink: 0;
}

.tree-row.active .tree-count {
  color: var(--blue-9);
}
</style>
