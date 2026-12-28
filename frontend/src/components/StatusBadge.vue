<script setup lang="ts">
import { computed } from 'vue'
import { statusLook } from '../status'

const props = defineProps<{ status: string }>()
const look = computed(() => statusLook(props.status))
</script>

<template>
  <span class="status-badge" :style="{ '--status-color': look.color }">{{ look.label }}</span>
</template>
