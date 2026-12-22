<script setup lang="ts">
import { useController } from './useController'

const {
  activeMode,
  models,
  sender,
  imageSender,
  audioSender,
  embeddingSender,
  rerankSender,
  videoSender,
  codeBaseUrl,
  goModelRelease,
  initialModel,
} = useController()
</script>

<template>
  <div class="playground-page">
    <lm-playground
      v-model:mode="activeMode"
      :models="models"
      :sender="sender"
      :image-sender="imageSender"
      :audio-sender="audioSender"
      :embedding-sender="embeddingSender"
      :rerank-sender="rerankSender"
      :video-sender="videoSender"
      :code-base-url="codeBaseUrl"
      :initial-model="initialModel"
      draft-key="llmpod:admin:playground:chat-draft"
      audio-sub-mode-key="llmpod:admin:playground:audio-sub-mode"
    >
      <template #image-empty>
        <n-button size="small" type="primary" @click="goModelRelease">
          前往发布中心
        </n-button>
      </template>
      <template #audio-empty>
        <n-button size="small" type="primary" @click="goModelRelease">
          前往发布中心
        </n-button>
      </template>
      <template #embedding-empty>
        <n-button size="small" type="primary" @click="goModelRelease">
          前往发布中心
        </n-button>
      </template>
      <template #rerank-empty>
        <n-button size="small" type="primary" @click="goModelRelease">
          前往发布中心
        </n-button>
      </template>
    </lm-playground>
  </div>
</template>

<style scoped>
.playground-page {
  flex: 1 1 0;
  min-height: 0;
  background: var(--c-page);
}
</style>
