<template>
  <div class="ui-file-grid">
    <slot />
  </div>
</template>

<style scoped>
.ui-file-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(10.5rem, 1fr));
  gap: .625rem;
  padding: .25rem .25rem .35rem;
}
</style>
