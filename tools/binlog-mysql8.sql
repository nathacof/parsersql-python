use d; set session binlog_format=ROW; set time_zone='+00:00';
create table j (id int primary key, j json, vis int invisible);
insert into j (id,j,vis) values (1,'{"a": [1, -2, 3.5, "é", true, false, null, {}, []], "big": 18446744073709551615, "neg": -9223372036854775808, "i32": 100000}',9),(2,null,null),(3,'"scalar"',1),
 (4, json_object('d', cast('2024-01-02 03:04:05.000006' as datetime(6)), 'dec', cast(1.10 as decimal(5,2)), 't', cast('-10:00:00' as time), 'dd', cast('2024-01-02' as date), 'b', x'00ff'),4),
 (5, json_object('long', repeat('x', 300), 'k', json_array(repeat('y', 200), 1)),5);
set session binlog_row_image=MINIMAL; update j set vis=10 where id=1; set session binlog_row_image=FULL;
set session binlog_row_value_options=PARTIAL_JSON; update j set j=json_set(j,'$.a[0]', 5) where id=1; set session binlog_row_value_options='';
create table mv (id int primary key, j json, key ((cast(j->'$.a' as unsigned array))), key ((lower(cast(j->>'$.b' as char(10)))))); insert into mv values (1,'{"a":[1,2],"b":"Q"}');
set session binlog_transaction_compression=ON; insert into st values (20,'compressed'); update st set s='c2' where id in (20,1); set session binlog_transaction_compression=OFF;
flush logs;
