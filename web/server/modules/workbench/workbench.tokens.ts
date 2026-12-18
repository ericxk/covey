/** workbench 模块里自己的注入令牌（T876）：过了闸门的库（workbench.guard.ts 的 gated），图片、附件各自的存放状态（workbench.blobs.ts） */
export const WB_DB = 'WORKBENCH_GATED_DB';
export const IMAGE_BLOBS = 'WORKBENCH_IMAGE_BLOBS';
export const UPLOAD_BLOBS = 'WORKBENCH_UPLOAD_BLOBS';
/** 库里有没有文件存储的路径列（images.thumb_path 等）：自托管提供 false（server/selfhost/schema.ts 不建这几列），妙搭不提供（还不知道，先试） */
export const BLOB_PATH_COLUMNS = 'WORKBENCH_BLOB_PATH_COLUMNS';
/** v110：插件面板的实时增量怎么给页面：自托管提供 'sse'（单进程、直连，GET .../stream 用 SSE 推）；妙搭不提供，按 'long_poll'
 *  （FaaS 网关下长连接有没有缓冲、会不会被掐还没实测，多实例时进程内叫醒也叫不到别的实例） */
export const PANEL_STREAM = 'WORKBENCH_PANEL_STREAM';
