/**
 * 插件中心的类别图标：市场卡片、已安装列表和详情页头共用，一类一个线条图标，底色取 PLUGIN_KIND_HUE。
 * 状态只看行右侧的状态胶囊，图标不再跟着状态变色。
 */
import React from 'react';
import { Bot, Cable, MessagesSquare, Puzzle, Server, Wrench, type LucideIcon } from 'lucide-react';
import { PLUGIN_KIND_HUE, PLUGIN_KIND_LABEL, type PluginKind } from '../plugins';

const KIND_ICON: Readonly<Record<PluginKind, LucideIcon>> = {
  channel: MessagesSquare,
  connector: Cable,
  tool: Wrench,
  agent: Bot,
  environment: Server,
  extension: Puzzle,
};

export const PluginKindIcon: React.FC<{ kind: PluginKind }> = ({ kind }) => {
  const Icon: LucideIcon = KIND_ICON[kind];
  const hue: string | null = PLUGIN_KIND_HUE[kind];
  return (
    <span
      className="plg-ico"
      data-kind={kind}
      title={PLUGIN_KIND_LABEL[kind]}
      style={hue ? ({ '--pc': hue } as React.CSSProperties) : undefined}
      aria-hidden="true"
    >
      <Icon />
    </span>
  );
};
