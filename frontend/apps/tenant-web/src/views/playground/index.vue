<script setup lang="ts">
import { useController } from './useController'

const {
  activeMode,
  models,
  apiKeys,
  apiKey,
  sender,
  imageSender,
  audioSender,
  embeddingSender,
  rerankSender,
  videoSender,
  codeBaseUrl,
  openCreateApiKey,
  goModelMarket,
  initialModel,
} = useController()
</script>

<template>
  <div class="playground-page">
    <lm-playground
      v-model:mode="activeMode"
      v-model:api-key="apiKey"
      :models="models"
      :initial-model="initialModel"
      :api-keys="apiKeys"
      :require-api-key="true"
      :sender="sender"
      :image-sender="imageSender"
      :audio-sender="audioSender"
      :embedding-sender="embeddingSender"
      :rerank-sender="rerankSender"
      :video-sender="videoSender"
      :code-base-url="codeBaseUrl"
      draft-key="llmpod:tenant:playground:chat-draft"
      audio-sub-mode-key="llmpod:tenant:playground:audio-sub-mode"
    >
      <template #api-key-empty>
        <n-button size="small" type="primary" @click="openCreateApiKey">
          创建 API Key
        </n-button>
      </template>
      <template #image-empty>
        <n-button size="small" type="primary" @click="goModelMarket">
          前往模型市场
        </n-button>
      </template>
      <template #audio-empty>
        <n-button size="small" type="primary" @click="goModelMarket">
          前往模型市场
        </n-button>
      </template>
      <template #embedding-empty>
        <n-button size="small" type="primary" @click="goModelMarket">
          前往模型市场
        </n-button>
      </template>
      <template #rerank-empty>
        <n-button size="small" type="primary" @click="goModelMarket">
          前往模型市场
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
