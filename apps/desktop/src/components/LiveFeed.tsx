import { describeEvent, type ActivityEvent } from "@dealpilot/shared";
import { useEffect, useState } from "react";

import { supabase } from "../lib/clients";
import { useI18n } from "../lib/i18n";
import { EventDot } from "./ui";

/** Live activity: last events, then every new one as it is inserted (Supabase Realtime + RLS). */
export function LiveFeed({ limit = 50 }: { limit?: number }) {
  const { language, tr } = useI18n();
  const [events, setEvents] = useState<ActivityEvent[]>([]);

  useEffect(() => {
    let active = true;
    void supabase
      .from("activity_events")
      .select("*")
      .order("occurred_at", { ascending: false })
      .limit(limit)
      .then(({ data }) => {
        if (active && data) setEvents(data as ActivityEvent[]);
      });
    const channel = supabase
      .channel("activity-feed")
      .on("postgres_changes", { event: "INSERT", schema: "public", table: "activity_events" }, (payload) => {
        setEvents((current) => [payload.new as ActivityEvent, ...current].slice(0, limit));
      })
      .subscribe();
    return () => {
      active = false;
      void supabase.removeChannel(channel);
    };
  }, [limit]);

  if (!events.length) return <p className="muted">{tr("noItems")}</p>;
  return (
    <ul className="feed" aria-live="polite">
      {events.map((event) => (
        <li key={event.id}>
          <EventDot severity={event.severity} />
          <span>{describeEvent(event, language)}</span>
          <time dateTime={event.occurred_at}>
            {new Date(event.occurred_at).toLocaleTimeString(language === "ar" ? "ar-SA" : "en-GB", { hour: "2-digit", minute: "2-digit" })}
          </time>
        </li>
      ))}
    </ul>
  );
}
