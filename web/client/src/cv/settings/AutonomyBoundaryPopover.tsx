/** 「放行边界」说明气泡（Base UI Popover）：电脑端挂在「托管与等待」页头右侧，手机端挂在顶栏右侧 44px 图标钮上。 */
import React from 'react';
import { Shield } from 'lucide-react';
import { Button, IconButton } from '@/components/ui/button';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';

export const AutonomyBoundaryPopover: React.FC<{ compact?: boolean }> = ({ compact = false }) => (
  <Popover>
    <PopoverTrigger
      render={
        compact ? (
          <IconButton
            type="button"
            variant="quiet"
            size="md"
            label="放行边界"
            className="aut-m-info-btn"
            data-testid="autonomy-boundary-trigger"
          >
            <Shield aria-hidden="true" />
          </IconButton>
        ) : (
          <Button
            type="button"
            variant="quiet"
            size="sm"
            className="aut-info-btn"
            data-testid="autonomy-boundary-trigger"
          >
            <Shield aria-hidden="true" />
            <span>放行边界</span>
          </Button>
        )
      }
    />
    <PopoverContent
      side="bottom"
      align="end"
      sideOffset={8}
      title="所有档位共用四条硬红线"
      className="aut-boundary-pop"
      data-testid="autonomy-boundary-popover"
    >
      <div className="aut-pop-grp">
        <div className="aut-pop-row">
          <i className="aut-pop-dot is-stop" aria-hidden="true" />
          <span>
            <b>五类高危一律硬停</b>：部署上线、删除或不可逆修改、花钱、对外发送、长时间占机器，以及你明说要自己定的题，代码级永远等你。
          </span>
        </div>
        <div className="aut-pop-row">
          <i className="aut-pop-dot is-stop" aria-hidden="true" />
          <span>
            <b>无人值守禁区永远拦截</b>：合入主干、推远端、跨设备命令与批量换配置，无论哪一档都不会自动推进。
          </span>
        </div>
      </div>
      <div className="aut-pop-grp">
        <div className="aut-pop-row">
          <i className="aut-pop-dot is-ok" aria-hidden="true" />
          <span>
            <b>三档逐级放开与双上限熔断</b>：轻度与标准默认只推单题常规单选；信任档仅在临时窗二次确认后开启，带单话题次数上限与连续时长熔断。
          </span>
        </div>
      </div>
      <div className="aut-pop-foot">
        自动推进以 Covey 代理身份提交，绝不算你本人同意或授权，也不写进长期记忆或决定；随时可全部暂停、停下来或改选。
      </div>
    </PopoverContent>
  </Popover>
);
