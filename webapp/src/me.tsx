import { createContext, useContext } from "react";

export interface Me {
  user_id: number;
  tz: string;
}

export const MeContext = createContext<Me>({ user_id: 0, tz: "Europe/Moscow" });

export function useMe(): Me {
  return useContext(MeContext);
}
