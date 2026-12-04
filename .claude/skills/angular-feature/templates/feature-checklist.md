# Angular feature checklist

Use only items relevant to the requested change. This is a reference aid, not a required completed artifact or authorization to expand scope.

- User story and acceptance criteria:
- Route/entry point:
- Authorization/guards:
- API models and errors:
- Form fields and validation:
- Loading state:
- Empty state:
- Error/retry state:
- Success feedback:
- Accessibility/focus/keyboard:
- Responsive behavior:
- Analytics/telemetry:
- Unit/component/E2E tests:

### Asynchronous button inside a selectable row

Exercise the interaction through the rendered row and button. A loading button can replace its icon before the click reaches the row. Stop propagation at the button before any early return, including a repeated-click guard. Keep ordinary row selection and keyboard activation working.

With a delayed response, click twice while the first request is pending. Verify one request, no unintended row selection and a usable button afterwards. Exercise success, HTTP failure and a successful response with missing or null data. Validate the body before using it and release the loading state on every exit (for example, with RxJS `finalize`). Check the visible result and that another attempt can start.

