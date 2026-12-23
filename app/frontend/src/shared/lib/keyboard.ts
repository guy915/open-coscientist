import type {KeyboardEvent} from 'react';

// Enter that confirms an input-method candidate (Japanese, Chinese, Korean)
// belongs to the text, not to the form. Safari ends composition before the
// keydown and marks it only with key code 229.
export function isSubmitEnter(event: KeyboardEvent): boolean {
  return (
    event.key === 'Enter' &&
    !event.shiftKey &&
    !event.nativeEvent.isComposing &&
    event.keyCode !== 229
  );
}
