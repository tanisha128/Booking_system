import type { MouseEvent } from "react";
import { flushSync } from "react-dom";
import { Link, useNavigate } from "react-router";
import type { LinkProps } from "react-router";

import { motionAllowed } from "../lib/motion";

/**
 * A link that cross-fades to the next page where the browser can (View Transitions).
 * Elsewhere, and with motion turned down, it is an ordinary link.
 */
export function TransitionLink({
  to,
  onClick,
  ...rest
}: LinkProps & { to: string }) {
  const navigate = useNavigate();

  function go(event: MouseEvent<HTMLAnchorElement>) {
    onClick?.(event);
    const plain =
      event.button === 0 &&
      !event.metaKey &&
      !event.ctrlKey &&
      !event.shiftKey &&
      !event.altKey;
    if (
      event.defaultPrevented ||
      !plain ||
      !("startViewTransition" in document) ||
      !motionAllowed()
    ) {
      return;
    }
    event.preventDefault();
    document.startViewTransition(() => {
      flushSync(() => {
        void navigate(to);
      });
    });
  }

  return <Link to={to} onClick={go} {...rest} />;
}
