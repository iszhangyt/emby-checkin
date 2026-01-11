## 这是 Nebula emby 的签到流程

这个与其他的签到方式有些不同
1. 签到机器人的用户名是 @Nebula_Account_bot
2. 首先发送 /start 命令后，机器人会回复一个消息，下面有一个不知道是不是按钮的东西（上面有“查看信息”的文字），点击后会弹出一个新的窗口，好像是 Mini Apps，具体看下图所示
这个 Mini Apps 界面也可以通过直接点击面板界面图片中，下面输入框旁边的面板按钮来打开
![面板界面](img/nebula.png)
![弹出的窗口-Mini Apps界面](img/nebula-1.png)

3. 在弹出的 Mini Apps 窗口中，往下滑可以看到一个“前往签到”的按钮，点击后会签到成功，如下图所示
![签到界面](img/nebula-2.png)



我通过burpsuite抓包，发现了这个请求包，不知道是不是对的，你看一下，为啥这个包没cookie呢，他是怎么认证的，直接请求接口，如何保证我的认证不会失效呢
```
签到的请求包
POST /api/v1/tg/checkin HTTP/2
Host: web.nebula-media.org
Content-Length: 0
Sec-Ch-Ua-Platform: "Windows"
User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36 Edg/143.0.0.0
Accept: application/json
Sec-Ch-Ua: "Microsoft Edge WebView2";v="143", "Microsoft Edge";v="143", "Chromium";v="143", "Not A(Brand";v="24"
X-Initdata: query_id=xxx&user=xxx&auth_date=xxx&signature=xxx&hash=xxx
Sec-Ch-Ua-Mobile: ?0
Origin: https://web.nebula-media.org
Sec-Fetch-Site: same-origin
Sec-Fetch-Mode: cors
Sec-Fetch-Dest: empty
Referer: https://web.nebula-media.org/
Accept-Encoding: gzip, deflate, br
Accept-Language: zh-CN,zh;q=0.9,en;q=0.8,en-GB;q=0.7,en-US;q=0.6
Priority: u=1, i

签到的响应包
HTTP/2 200 OK
Date: Sun, 11 Jan 2026 16:36:53 GMT
Content-Type: application/json; charset=utf-8
Cache-Control: no-store, no-cache, must-revalidate, proxy-revalidate
Expires: 0
Pragma: no-cache
Server: cloudflare
Via: 1.1 Caddy
X-Request-Id: 00298d12-0f07-4e11-bb83-f277daeab2a9
X-Served-By: web.nebula-media.org
Cf-Cache-Status: DYNAMIC
Report-To: {"group":"cf-nel","max_age":604800,"endpoints":[{"url":"https://a.nel.cloudflare.com/report/v4?s=8G5JQE%2BwG2j5lWkvUbXA0mYCwDH0j%2BP7GnXJHwqOtHxGJcfbj97PXoAu0twkAntp%2BTHlsTbY9K3d9ELpPUX%2FL6WsH97CAKj5V94AaH0L1HumjGT7"}]}
Nel: {"report_to":"cf-nel","success_fraction":0.0,"max_age":604800}
Expect-Ct: max-age=86400, enforce
Referrer-Policy: same-origin
X-Content-Type-Options: nosniff
X-Frame-Options: SAMEORIGIN
X-Xss-Protection: 1; mode=block
Cf-Ray: 9bc5d5e5b86f10a2-HKG
Alt-Svc: h3=":443"; ma=86400

{"code":200,"message":"Success","data":{"coin":5}}

重复签到的响应包
HTTP/2 500 Internal Server Error
Date: Sun, 11 Jan 2026 16:37:53 GMT
Content-Type: application/json; charset=utf-8
Content-Length: 55
Cache-Control: no-store, no-cache, must-revalidate, proxy-revalidate
Expires: 0
Pragma: no-cache
Server: cloudflare
Via: 1.1 Caddy
X-Request-Id: 2861f3e9-909b-4009-abe3-51fab9c83edd
Cf-Cache-Status: DYNAMIC
Report-To: {"group":"cf-nel","max_age":604800,"endpoints":[{"url":"https://a.nel.cloudflare.com/report/v4?s=m5RaR5O5YO8Vpy3MP7d%2FUsaRjv4NwZ3qi5mtoXok0mHYN0ajXcYd5HAHCiKzI2wYi7rdbUHACCQlsELgu6cEe%2BQ0c5xczmSF4sUHjYaI5EkO55cC"}]}
Nel: {"report_to":"cf-nel","success_fraction":0.0,"max_age":604800}
Expect-Ct: max-age=86400, enforce
Referrer-Policy: same-origin
X-Content-Type-Options: nosniff
X-Frame-Options: SAMEORIGIN
X-Xss-Protection: 1; mode=block
Cf-Ray: 9bc5d75f39dd0945-HKG
Alt-Svc: h3=":443"; ma=86400

{"code":500,"message":"Failed to check in","data":null}

```
账号信息包，似乎可以通过这个包判断是否签到过了
```
账号信息请求包
GET /api/v1/tg/info HTTP/2
Host: web.nebula-media.org
Sec-Ch-Ua-Platform: "Windows"
User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36 Edg/143.0.0.0
Sec-Ch-Ua: "Microsoft Edge WebView2";v="143", "Microsoft Edge";v="143", "Chromium";v="143", "Not A(Brand";v="24"
X-Initdata: query_id=xxx&user=xxx&auth_date=xxx&signature=xxx&hash=xxx
Sec-Ch-Ua-Mobile: ?0
Accept: */*
Sec-Fetch-Site: same-origin
Sec-Fetch-Mode: cors
Sec-Fetch-Dest: empty
Referer: https://web.nebula-media.org/
Accept-Encoding: gzip, deflate, br
Accept-Language: zh-CN,zh;q=0.9,en;q=0.8,en-GB;q=0.7,en-US;q=0.6
Priority: u=1, i

签到完成前的账号信息的响应包
HTTP/2 200 OK
Date: xxx
Content-Type: application/json; charset=utf-8
Cache-Control: no-store, no-cache, must-revalidate, proxy-revalidate
Expires: 0
Pragma: no-cache
Server: cloudflare
Via: 1.1 Caddy
X-Request-Id: afc21488-71b7-4e98-8d53-6f153548e04f
X-Served-By: web.nebula-media.org
Cf-Cache-Status: DYNAMIC
Report-To: {"group":"cf-nel","max_age":604800,"endpoints":[{"url":"https://a.nel.cloudflare.com/report/v4?s=faAaVLZrrlUtDM%2B0IfS5qcGZS8FUSIT0KMIBB%2FuHYfbSw776RZiYjoMkoseCWAWFAmn85v26DMWl9eGcZ%2FKcDiSlbTl9pvNb2FEKn%2Fjj64sXjYmm"}]}
Nel: {"report_to":"cf-nel","success_fraction":0.0,"max_age":604800}
Expect-Ct: max-age=86400, enforce
Referrer-Policy: same-origin
X-Content-Type-Options: nosniff
X-Frame-Options: SAMEORIGIN
X-Xss-Protection: 1; mode=block
Cf-Ray: 9bc5cae6b9dccd2f-HKG
Alt-Svc: h3=":443"; ma=86400

{"code":200,"message":"Success","data":{"telegram_id":xxx,"emby_id":"xxx","password":"xxx","balance":xxx,"has_plan":true,"expire_time":"xxx","has_check_in":false,"disabled":false,"next_check_in":"xxx","is_admin":false,"is_vip":false,"last_play_history":{"title":"弹珠汽水瓶里的千岁同学 - S1, Ep5 - 暂时的起点","play_time":"xxx"}}}

签到完成后的账号信息的响应包
HTTP/2 200 OK
Date: xxx
Content-Type: application/json; charset=utf-8
Cache-Control: no-store, no-cache, must-revalidate, proxy-revalidate
Expires: 0
Pragma: no-cache
Server: cloudflare
Via: 1.1 Caddy
X-Request-Id: xxx
X-Served-By: web.nebula-media.org
Cf-Cache-Status: DYNAMIC
Report-To: {"group":"cf-nel","max_age":604800,"endpoints":[{"url":"https://a.nel.cloudflare.com/report/v4?s=tOXUA0aODj0QgZhIKffKZXU1o4xGuuRSYYfwA91td9%2BQOrL9y6kx%2FvcVZKfgoiNiPl%2FwblhSrvL3OBkSTh4nHq6r8JYdFafL3VuPl1JBce%2BxKw%3D%3D"}]}
Nel: {"report_to":"cf-nel","success_fraction":0.0,"max_age":604800}
Expect-Ct: max-age=86400, enforce
Referrer-Policy: same-origin
X-Content-Type-Options: nosniff
X-Frame-Options: SAMEORIGIN
X-Xss-Protection: 1; mode=block
Cf-Ray: 9bc5ded6aaee219a-HKG
Alt-Svc: h3=":443"; ma=86400

{"code":200,"message":"Success","data":{"telegram_id":xxx,"emby_id":"xxx","password":"xxx","balance":xxx,"has_plan":true,"expire_time":"xxx","has_check_in":true,"disabled":false,"next_check_in":"xxx","is_admin":false,"is_vip":false,"last_play_history":{"title":"弹珠汽水瓶里的千岁同学 - S1, Ep5 - 暂时的起点","play_time":"xxx"}}}
```


以下是一些其他的请求包与响应包，我不知道有没有用
```
请求包
GET /api/v1/guest/config HTTP/2
Host: web.nebula-media.org
Sec-Ch-Ua-Platform: "Windows"
User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36 Edg/143.0.0.0
Sec-Ch-Ua: "Microsoft Edge WebView2";v="143", "Microsoft Edge";v="143", "Chromium";v="143", "Not A(Brand";v="24"
X-Initdata: query_id=xxx&user=xxx&auth_date=xxx&signature=xxx&hash=xxx
Sec-Ch-Ua-Mobile: ?0
Accept: */*
Sec-Fetch-Site: same-origin
Sec-Fetch-Mode: cors
Sec-Fetch-Dest: empty
Referer: https://web.nebula-media.org/
Accept-Encoding: gzip, deflate, br
Accept-Language: zh-CN,zh;q=0.9,en;q=0.8,en-GB;q=0.7,en-US;q=0.6
Priority: u=1, i

响应包
HTTP/2 200 OK
Date: Sun, 11 Jan 2026 16:29:22 GMT
Content-Type: application/json; charset=utf-8
Cache-Control: no-store, no-cache, must-revalidate, proxy-revalidate
Expires: 0
Pragma: no-cache
Server: cloudflare
Via: 1.1 Caddy
X-Request-Id: d5c1279e-2f4b-4c90-8a58-69376a6ddcf0
X-Served-By: web.nebula-media.org
Cf-Cache-Status: DYNAMIC
Report-To: {"group":"cf-nel","max_age":604800,"endpoints":[{"url":"https://a.nel.cloudflare.com/report/v4?s=4Xmsu5gchOxys139cpQeDk7o3OF5LzA30Vh6iMqX1dPV%2BKjwMAjin1%2Be2Dljx8p5ZFHgoszxKhSimleUqzn3OsoDLQzKI1j2CQMBUF2aztaqIfeh"}]}
Nel: {"report_to":"cf-nel","success_fraction":0.0,"max_age":604800}
Expect-Ct: max-age=86400, enforce
Referrer-Policy: same-origin
X-Content-Type-Options: nosniff
X-Frame-Options: SAMEORIGIN
X-Xss-Protection: 1; mode=block
Cf-Ray: 9bc5cae6a9aacd2f-HKG
Alt-Svc: h3=":443"; ma=86400

{"code":200,"message":"Success","data":{"ad":"true","ad_link":"https://m.ssone.io/#/register?code=xxx","announcement":"Nebula Dashboard重构版本前后端上线啦！","channel_link":"https://t.me/Nebula_Media","create_credit":"2000","docs_link":"https://wiki.nebula-media.org","enable_checkin":"true","enable_credit_register":"false","enable_global_register":"true","enable_invite":"false","enable_invite_register":"true","enable_public_register":"false","enable_renew":"true","group_link":"https://t.me/NebulaMediaUser","invite_credit":"1000","invite_limit":"0","renewal_balance":"80"}}
```

```
请求包
GET /api/v1/user/servers HTTP/2
Host: web.nebula-media.org
Sec-Ch-Ua-Platform: "Windows"
User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36 Edg/143.0.0.0
Sec-Ch-Ua: "Microsoft Edge WebView2";v="143", "Microsoft Edge";v="143", "Chromium";v="143", "Not A(Brand";v="24"
X-Initdata: query_id=xxx&user=xxx&auth_date=xxx&signature=xxx&hash=xxx
Sec-Ch-Ua-Mobile: ?0
Accept: */*
Sec-Fetch-Site: same-origin
Sec-Fetch-Mode: cors
Sec-Fetch-Dest: empty
Referer: https://web.nebula-media.org/
Accept-Encoding: gzip, deflate, br
Accept-Language: zh-CN,zh;q=0.9,en;q=0.8,en-GB;q=0.7,en-US;q=0.6
Priority: u=1, i

响应包
HTTP/2 200 OK
Date: Sun, 11 Jan 2026 16:29:22 GMT
Content-Type: application/json; charset=utf-8
Cache-Control: no-store, no-cache, must-revalidate, proxy-revalidate
Expires: 0
Pragma: no-cache
Server: cloudflare
Via: 1.1 Caddy
X-Request-Id: 10036ebf-71af-42ce-993f-57d5e9eb9443
X-Served-By: web.nebula-media.org
Cf-Cache-Status: DYNAMIC
Report-To: {"group":"cf-nel","max_age":604800,"endpoints":[{"url":"https://a.nel.cloudflare.com/report/v4?s=BpTAEdfLhV9EfvJ5FjqTUwjcW5CjkzWrrOXkoWffo5hZWhxqzoIOp%2FS2u8tPuWo1njkPtvIZdmS70sXeNDilh7Vy9wfrDgF5yl1uyY5hTskTbKw9"}]}
Nel: {"report_to":"cf-nel","success_fraction":0.0,"max_age":604800}
Expect-Ct: max-age=86400, enforce
Referrer-Policy: same-origin
X-Content-Type-Options: nosniff
X-Frame-Options: SAMEORIGIN
X-Xss-Protection: 1; mode=block
Cf-Ray: 9bc5cae6b9dfcd2f-HKG
Alt-Svc: h3=":443"; ma=86400

{"code":200,"message":"Success","data":{"Nebula Media":"https://emby.nebula-media.org:443"}}
```

