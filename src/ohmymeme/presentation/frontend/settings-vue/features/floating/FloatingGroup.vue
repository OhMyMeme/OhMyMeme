<script setup lang="ts">
import { NCheckbox, NInputNumber } from 'naive-ui'
import { markDirty, settings } from '../../shared/store'

const sizeInput = { id: 's-floating-size', inputmode: 'numeric' } as const
const opacityInput = { id: 's-floating-opacity', inputmode: 'numeric' } as const
const delayInput = { id: 's-floating-delay', inputmode: 'numeric' } as const
</script>

<template>
  <section class="section" aria-labelledby="floating-open-title">
    <h3 id="floating-open-title" class="section-title">呼出与关闭</h3>
    <div class="form-group">
      <label for="s-floating-position">呼出位置</label>
      <select id="s-floating-position" v-model="settings.floating_position" @change="markDirty">
        <option value="cursor">鼠标附近</option>
        <option value="remember">上次位置</option>
        <option value="fixed">固定位置</option>
      </select>
    </div>
    <div class="form-group">
      <label for="s-floating-action">选中表情后的操作</label>
      <select id="s-floating-action" v-model="settings.floating_action" aria-describedby="floating-send-risk" @change="markDirty">
        <option value="paste">粘贴到原应用</option>
        <option value="copy">复制到剪贴板</option>
        <option value="send">粘贴并自动发送</option>
      </select>
      <p id="floating-send-risk" class="field-note">Windows 自动发送会模拟粘贴并按 Enter，可能直接发到当前会话。如果应用拒绝或延迟接收图片，可能发出已有草稿。其他系统仅复制到剪贴板。</p>
    </div>
    <div class="check-row">
      <NCheckbox :checked="settings.floating_hide_outside !== false" @update:checked="(value) => { settings.floating_hide_outside = value; markDirty() }">点击悬浮窗外时关闭</NCheckbox>
    </div>
    <div class="check-row">
      <NCheckbox :checked="settings.disable_auto_hide === true" @update:checked="(value) => { settings.disable_auto_hide = value; markDirty() }">完成操作后保持悬浮窗可见</NCheckbox>
    </div>
  </section>

  <section class="section" aria-labelledby="floating-content-title">
    <h3 id="floating-content-title" class="section-title">表情与预览</h3>
    <div class="form-group">
      <label for="s-floating-default">默认分组</label>
      <select id="s-floating-default" v-model="settings.floating_default" @change="markDirty">
        <option value="recent">最近使用</option>
        <option value="favorites">收藏夹</option>
        <option value="all">全部表情</option>
      </select>
    </div>
    <div class="check-row">
      <NCheckbox :checked="settings.floating_remember_group === true" @update:checked="(value) => { settings.floating_remember_group = value; markDirty() }">优先打开上次使用的分组</NCheckbox>
    </div>
    <div class="check-row">
      <NCheckbox :checked="settings.floating_preview !== false" @update:checked="(value) => { settings.floating_preview = value; markDirty() }">悬停时显示大图预览</NCheckbox>
    </div>
    <div v-if="settings.floating_preview !== false" class="form-group">
      <label for="s-floating-delay">预览延迟（毫秒）</label>
      <NInputNumber
        :value="settings.floating_delay ?? null" :input-props="delayInput" :min="0" :max="5000" :precision="0" :show-button="false"
        @update:value="(value) => { if (value != null) { settings.floating_delay = value; markDirty() } }"
      />
    </div>
    <div class="form-group">
      <label for="s-floating-animation">动图播放</label>
      <select id="s-floating-animation" v-model="settings.floating_animation" @change="markDirty">
        <option value="always">始终播放</option>
        <option value="hover">悬停时播放</option>
        <option value="never">静止显示</option>
      </select>
    </div>
  </section>

  <section class="section" aria-labelledby="floating-appearance-title">
    <h3 id="floating-appearance-title" class="section-title">窗口与外观</h3>
    <div class="form-group">
      <label for="s-floating-size">表情格目标宽度（像素）</label>
      <NInputNumber
        :value="settings.floating_size ?? null" :input-props="sizeInput" :min="40" :max="240" :precision="0" :show-button="false"
        @update:value="(value) => { if (value != null) { settings.floating_size = value; markDirty() } }"
      />
      <p class="field-note">拖动窗口右下角可自动增减列数。默认宽度为 72 像素，每格在 64 到 80 像素之间调整。</p>
    </div>
    <div class="form-group">
      <label for="s-floating-opacity">不透明度（%）</label>
      <NInputNumber
        :value="settings.floating_opacity ?? null" :input-props="opacityInput" :min="20" :max="100" :precision="0" :show-button="false"
        @update:value="(value) => { if (value != null) { settings.floating_opacity = value; markDirty() } }"
      />
    </div>
    <div class="check-row">
      <NCheckbox :checked="settings.floating_remember_size !== false" @update:checked="(value) => { settings.floating_remember_size = value; markDirty() }">记住窗口尺寸</NCheckbox>
    </div>
    <div class="check-row">
      <NCheckbox :checked="settings.floating_topmost !== false" @update:checked="(value) => { settings.floating_topmost = value; markDirty() }">悬浮窗置顶</NCheckbox>
    </div>
    <div class="check-row">
      <NCheckbox :checked="settings.floating_bar !== false" @update:checked="(value) => { settings.floating_bar = value; markDirty() }">显示底部分组栏</NCheckbox>
    </div>
  </section>
</template>

<style scoped>
h3 { margin-block: 0; }

select {
  box-sizing: border-box;
  inline-size: 100%;
  min-block-size: 34px;
  padding-inline: 10px;
  border: 1px solid var(--gray-9);
  border-radius: var(--radius-sm);
  background: var(--gray-3);
  color: var(--gray-12);
  color-scheme: dark;
  font: inherit;
}

.field-note {
  margin-block: 6px 0;
  color: var(--gray-11);
  font-size: 0.8125rem;
  line-height: 1.5;
}

:deep(.n-input__input-el) { font-variant-numeric: tabular-nums; }
</style>
