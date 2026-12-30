create database d; use d;
create table st (id int primary key, s varchar(80)) engine=InnoDB;
set session binlog_format=STATEMENT;
insert into st values (1, 'one'), (2, 'multi
line
/*!*/;
# at 4
DELIMITER ;');
set @u = 'it''s';
insert into st values (3, @u);
set sql_mode='ANSI_QUOTES,NO_BACKSLASH_ESCAPES';
insert into "st" values (4, 'back\');
set sql_mode='';
set timestamp=1700000000.123456;
insert into st values (5, now(6));
set timestamp=default;
set session binlog_format=ROW;
create table v (id int unsigned not null primary key, i1 tinyint, u1 tinyint unsigned, i2 smallint, i3 mediumint, u3 mediumint unsigned, i4 int, i8 bigint, u8 bigint unsigned,
 f float, d double, de decimal(30,10), d0 decimal(5,0), d9 decimal(18,9), b bit(12), y year, dt date, ti time, ti3 time(3), ti6 time(6), dm datetime, dm2 datetime(2), dm5 datetime(5), ts timestamp null, ts6 timestamp(6) null,
 c char(5), cu char(100) character set utf8, vs varchar(20), vl varchar(300), bi binary(4), vb varbinary(4), t tinytext, m mediumblob, e enum('a','b','c'), s set('x','y','z')) default charset=utf8;
set time_zone='+00:00';
insert into v values (1,-128,255,-32768,-8388608,16777215,-2147483648,-9223372036854775808,18446744073709551615, 1.5,-2.25,-12345678901234567890.0123456789,-99999,123456789.987654321,b'101010101010',2024,'2024-02-29','-838:59:59','-00:00:00.5','-10:11:12.000001','2024-12-31 23:59:59','2024-01-02 03:04:05.67','1000-01-01 00:00:00.00001','2024-01-02 03:04:05','2024-01-02 03:04:05.000006','ab','é','x
y',repeat('z',300),x'00ff',x'0102','tiny',x'00',  'c','x,z');
insert into v (id) values (2),(4294967295);
insert into v (id,y,dt,ti,ti3,ti6,dm,de,d0) values (3,0,'0000-00-00','00:00:00','12:00:00.125','838:59:58.999999','0000-00-00 00:00:00',0.0000000001,7);
update v set i1=5, vs='it''s' where id in (1,2);
delete from v where id > 3;
begin; insert into st values (10,'ten'); insert into v (id,i4) values (7,77); insert into st select id+100, s from st; commit;
create table t2 like st; insert into t2 select * from st where id = 1;
create table geo (id int primary key, g geometry); create user 'u'@'%' identified by 'hunter2-Test1!';
drop table t2; insert into geo values (1,point(1,2));
set session binlog_format=STATEMENT; load data infile 'LOADFILE' into table st (id, s); set session binlog_format=ROW;
-- HIDE
insert into st values (30, 'no statement');
-- SHOW
flush logs;
