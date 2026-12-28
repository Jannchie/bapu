<template>
  <div class="veil"><span>松手打开</span></div>
</template>

<style scoped>
.veil {
  position: fixed;
  inset: 0;
  z-index: var(--z-overlay);
  display: grid;
  place-items: center;
  pointer-events: none;
  background: var(--scrim);
}

.veil span {
  padding: 1rem 1.5rem;
  font-weight: 500;
  background: var(--pop);
  border-radius: var(--radius-lg);
}
</style>
