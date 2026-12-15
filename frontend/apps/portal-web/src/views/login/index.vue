<script setup lang="ts">
import { computed } from 'vue'
import { useThemeBase } from '@repo/hooks'
import LoginBackground from './components/LoginBackground.vue'
import { useController } from './useController'

const {
  form,
  errors,
  passwordVisible,
  submitting,
  formId,
  validateField,
  clearFieldError,
  togglePasswordVisible,
  submit,
  handleForgotPassword,
  maintenanceActive,
  maintenanceMessage,
} = useController()

// 后端下发登录页背景(缓存于 app_remote_theme,刷新不闪);未下发时保持默认星空背景
const { loginBackground, loginPrimary, remoteTheme } = useThemeBase()
// 背景优先级:背景图 > 登录页主色(纯色) > 默认星空;主色仅显式配置时启用纯色背景
const bgType = computed(() => {
  if (loginBackground.value) return 'image'
  if (remoteTheme.value.loginPrimary) return 'color'
  return 'starfield'
})

function handleSubmit() {
  submit().catch(() => undefined)
}
</script>

<template>
  <div class="bg-brand-dark relative flex h-screen items-center justify-center overflow-hidden">
    <LoginBackground :type="bgType" :image="loginBackground" :color="loginPrimary" />
    <div
      class="bg-fill-1 rounded-[1.2rem] min-h-[52rem] w-[88rem] max-w-92vw relative flex overflow-hidden shadow-2xl"
    >
      <!-- 左侧品牌插画:直接渲染轻量矢量图 + 纯 CSS 微光氛围,零 lottie-web 运行时开销;窄屏(<lg)隐藏 -->
      <div class="login-hero w-[48rem] relative shrink-0 max-lg:hidden overflow-hidden">
        <img
          src="/images/login-bg-left.svg"
          alt="LLMPod"
          decoding="async"
          class="h-full w-full object-cover"
        />
        <span class="login-hero__sheen" aria-hidden="true" />
      </div>

      <!-- 右侧极轻原生语义化登录表单:与主应用消费同一套 --c-*/--n-* 设计 token -->
      <div class="px-[2.4rem] md:px-[5.6rem] flex flex-1 flex-col justify-center py-[3.2rem]">
        <div class="mb-[2.8rem] flex flex-col items-center">
          <img
            src="/logo.ico"
            alt="LLMPod"
            class="h-[4.4rem] w-[4.4rem] text-primary mb-[1.2rem]"
          />
          <h1 class="text-strong text-xl font-semibold">登录您的LLMPod</h1>
        </div>

        <!-- 维护期横幅:提交前读注入种子常显,登录被拒后刷新文案 -->
        <div v-if="maintenanceActive" role="alert" class="login-alert mb-[1.6rem]">
          <svg class="login-alert__icon" viewBox="0 0 24 24" aria-hidden="true">
            <path
              fill="currentColor"
              d="M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20Zm0 13a1 1 0 1 1 0 2 1 1 0 0 1 0-2Zm0-8a1 1 0 0 1 1 1v5a1 1 0 1 1-2 0V8a1 1 0 0 1 1-1Z"
            />
          </svg>
          <span>{{ maintenanceMessage }}</span>
        </div>

        <form :id="formId" novalidate @submit.prevent="handleSubmit">
          <div class="login-field mb-[2rem]">
            <input
              v-model="form.username"
              type="text"
              name="username"
              autocomplete="username"
              placeholder="用户名"
              required
              spellcheck="false"
              autocapitalize="off"
              enterkeyhint="next"
              :disabled="submitting"
              :aria-invalid="Boolean(errors.username)"
              :aria-describedby="errors.username ? 'login-username-error' : undefined"
              :class="['login-input', { 'login-input--error': Boolean(errors.username) }]"
              @blur="validateField('username')"
              @input="clearFieldError('username')"
            />
            <p v-if="errors.username" id="login-username-error" role="alert" class="login-error">
              {{ errors.username }}
            </p>
          </div>

          <div class="login-field mb-[1.6rem]">
            <div class="relative">
              <input
                v-model="form.password"
                :type="passwordVisible ? 'text' : 'password'"
                name="password"
                autocomplete="current-password"
                placeholder="密码"
                required
                enterkeyhint="done"
                :disabled="submitting"
                :aria-invalid="Boolean(errors.password)"
                :aria-describedby="errors.password ? 'login-password-error' : undefined"
                :class="[
                  'login-input login-input--password',
                  { 'login-input--error': Boolean(errors.password) },
                ]"
                @blur="validateField('password')"
                @input="clearFieldError('password')"
              />
              <button
                type="button"
                class="login-eye-btn"
                :aria-label="passwordVisible ? '隐藏密码' : '显示密码'"
                :disabled="submitting"
                @click="togglePasswordVisible"
              >
                <svg
                  v-if="passwordVisible"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="1.8"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                  aria-hidden="true"
                >
                  <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7Z" />
                  <circle cx="12" cy="12" r="3" />
                </svg>
                <svg
                  v-else
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="1.8"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                  aria-hidden="true"
                >
                  <path
                    d="M17.94 17.94A10.94 10.94 0 0 1 12 19c-6.5 0-10-7-10-7a21.8 21.8 0 0 1 5.06-5.94M9.9 5.24A10.9 10.9 0 0 1 12 5c6.5 0 10 7 10 7a21.8 21.8 0 0 1-3.17 4.49M14.12 14.12a3 3 0 1 1-4.24-4.24"
                  />
                  <line x1="2" y1="2" x2="22" y2="22" />
                </svg>
              </button>
            </div>
            <p v-if="errors.password" id="login-password-error" role="alert" class="login-error">
              {{ errors.password }}
            </p>
          </div>

          <div class="mb-[2.4rem] flex items-center justify-between text-[1.2rem]">
            <label class="login-remember">
              <input
                v-model="form.remember"
                type="checkbox"
                class="login-checkbox"
                :disabled="submitting"
              />
              <span class="login-checkbox-box" aria-hidden="true">
                <svg viewBox="0 0 12 10" fill="none">
                  <path
                    d="M1.5 5.2 4.5 8.2 10.5 1.8"
                    stroke="currentColor"
                    stroke-width="1.8"
                    stroke-linecap="round"
                    stroke-linejoin="round"
                  />
                </svg>
              </span>
              <span class="text-default">记住我</span>
            </label>
            <button
              type="button"
              class="login-link"
              :disabled="submitting"
              @click="handleForgotPassword"
            >
              忘记密码?
            </button>
          </div>
        </form>

        <!-- 原生 submit 按钮关联 formId:浏览器/密码管理器将其识别为真实登录表单提交 -->
        <button
          type="submit"
          :form="formId"
          :disabled="submitting"
          class="login-submit mt-[6.5rem]"
        >
          <svg
            v-if="submitting"
            class="login-submit__spinner"
            viewBox="0 0 24 24"
            fill="none"
            aria-hidden="true"
          >
            <circle
              cx="12"
              cy="12"
              r="9"
              stroke="currentColor"
              stroke-width="2.5"
              stroke-linecap="round"
              stroke-dasharray="42 20"
            />
          </svg>
          <span>登录</span>
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.login-hero__sheen {
  position: absolute;
  inset: 0;
  pointer-events: none;
  background: linear-gradient(
    115deg,
    transparent 35%,
    rgba(255, 255, 255, 0.08) 50%,
    transparent 65%
  );
  transform: translateX(-100%);
  animation: login-hero-sheen 7s ease-in-out infinite;
}

@keyframes login-hero-sheen {
  0%,
  25% {
    transform: translateX(-100%);
  }
  75%,
  100% {
    transform: translateX(100%);
  }
}

.login-alert {
  display: flex;
  align-items: flex-start;
  gap: 0.8rem;
  padding: 1rem 1.4rem;
  border-radius: 0.3rem;
  font-size: 1.2rem;
  line-height: 1.6;
  background-color: rgba(var(--n-warning-color), 0.08);
  border: 1px solid rgba(var(--n-warning-color), 0.25);
  color: rgb(var(--n-warning-color));
}

.login-alert__icon {
  flex-shrink: 0;
  width: 1.6rem;
  height: 1.6rem;
  margin-top: 0.15rem;
}

.login-field {
  position: relative;
}

.login-input {
  width: 100%;
  height: 4rem;
  padding: 0 1.2rem;
  border: 1px solid var(--c-line);
  border-radius: 0.3rem;
  background-color: var(--c-fill-1);
  color: var(--c-default);
  font-size: 1.4rem;
  line-height: 1.5;
  outline: none;
  transition:
    border-color 0.2s ease,
    background-color 0.2s ease;

  &::placeholder {
    color: var(--c-tertiary);
  }

  &:hover:not(:disabled) {
    border-color: rgb(var(--n-primary-color-hover));
  }

  &:focus {
    border-color: rgb(var(--n-primary-color));
  }

  &:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }
}

:global(html.dark) .login-input {
  background-color: transparent;
}

.login-input--password {
  padding-right: 3.6rem;
}

.login-input--error,
.login-input--error:hover,
.login-input--error:focus {
  border-color: rgb(var(--n-error-color));
}

.login-eye-btn {
  position: absolute;
  top: 50%;
  right: 1rem;
  transform: translateY(-50%);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 2.2rem;
  height: 2.2rem;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--c-icon);
  cursor: pointer;
  transition: color 0.2s ease;

  svg {
    width: 1.6rem;
    height: 1.6rem;
  }

  &:hover:not(:disabled) {
    color: var(--c-default);
  }

  &:disabled {
    cursor: not-allowed;
    opacity: 0.5;
  }
}

.login-error {
  margin-top: 0.4rem;
  font-size: 1.2rem;
  line-height: 1.4;
  color: rgb(var(--n-error-color));
}

.login-remember {
  display: inline-flex;
  align-items: center;
  gap: 0.8rem;
  cursor: pointer;
  user-select: none;
}

.login-checkbox {
  position: absolute;
  opacity: 0;
  width: 0;
  height: 0;
  pointer-events: none;
}

.login-checkbox-box {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 1.6rem;
  height: 1.6rem;
  border: 1px solid var(--c-line-strong);
  border-radius: 0.2rem;
  background-color: transparent;
  color: transparent;
  transition:
    background-color 0.2s ease,
    border-color 0.2s ease,
    color 0.2s ease;

  svg {
    width: 1.1rem;
    height: 1.1rem;
  }
}

.login-checkbox:checked + .login-checkbox-box {
  background-color: var(--c-primary);
  border-color: var(--c-primary);
  color: #fff;
}

.login-checkbox:focus-visible + .login-checkbox-box {
  outline: 2px solid rgba(var(--n-primary-color), 0.35);
  outline-offset: 2px;
}

.login-link {
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--c-primary-text);
  font-size: 1.2rem;
  cursor: pointer;
  transition: opacity 0.2s ease;

  &:hover:not(:disabled) {
    opacity: 0.8;
  }

  &:disabled {
    cursor: not-allowed;
    opacity: 0.5;
  }
}

.login-submit {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 0.8rem;
  width: 100%;
  height: 4rem;
  padding: 0 1.8rem;
  border: 0;
  border-radius: 0.3rem;
  background-color: var(--c-primary);
  color: #fff;
  font-size: 1.4rem;
  font-weight: 500;
  cursor: pointer;
  transition:
    background-color 0.2s ease,
    opacity 0.2s ease;

  &:hover:not(:disabled) {
    background-color: rgb(var(--n-primary-color-hover));
  }

  &:active:not(:disabled) {
    background-color: rgb(var(--n-primary-color-pressed));
  }

  &:focus-visible {
    outline: 2px solid rgba(var(--n-primary-color), 0.45);
    outline-offset: 2px;
  }

  &:disabled {
    opacity: 0.65;
    cursor: not-allowed;
  }
}

.login-submit__spinner {
  width: 1.6rem;
  height: 1.6rem;
  animation: login-spin 0.9s linear infinite;
}

@keyframes login-spin {
  to {
    transform: rotate(360deg);
  }
}

@media (prefers-reduced-motion: reduce) {
  .login-hero__sheen {
    animation: none;
    display: none;
  }
}
</style>
