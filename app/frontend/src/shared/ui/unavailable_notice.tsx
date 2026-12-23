import type {ReactNode} from 'react';
import {Link} from 'react-router-dom';
import {buttonClasses} from './button';

// Fills a workspace page whose chat or run cannot be shown.
export function UnavailableNotice({
  title,
  action,
  children,
}: {
  title: string;
  action?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section
      role="alert"
      className="mx-auto w-[min(100%_-_3rem,36rem)] py-[clamp(3rem,10vw,7rem)] text-cosci-fg"
    >
      <h2 className="m-0 text-[1.75rem] leading-tight font-normal">{title}</h2>
      <p className="mt-4 mb-0 text-cosci-muted">{children}</p>
      <div className="mt-6 flex flex-wrap gap-3">
        <Link to="/" className={buttonClasses({variant: 'filled'})}>
          Go to home
        </Link>
        {action}
      </div>
    </section>
  );
}
