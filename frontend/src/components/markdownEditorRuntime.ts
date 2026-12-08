import { Crepe, CrepeFeature } from '@milkdown/crepe'
import '@milkdown/crepe/theme/common/style.css'
import '@milkdown/crepe/theme/frame.css'

export type MarkdownEditorInstance = Crepe

export function createCrepeEditor(
  root: HTMLElement,
  defaultValue: string,
  placeholder: string,
  onMarkdownUpdated: (markdown: string, prev: string) => void,
): MarkdownEditorInstance {
  const crepe = new Crepe({
    root,
    defaultValue,
    features: { [CrepeFeature.TopBar]: true },
    featureConfigs: { [CrepeFeature.Placeholder]: { text: placeholder } },
  })
  crepe.on((listener) => {
    listener.markdownUpdated((_ctx, markdown, prev) => {
      onMarkdownUpdated(markdown, prev)
    })
  })
  return crepe
}
